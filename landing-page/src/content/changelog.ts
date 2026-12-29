import type { L10n } from '../prefs'

export type Release = {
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
    version: '2026.12.29',
    date: '2026-12-29',
    title: {
      en: 'Sidebar ISO last-message timestamps & `last_active_on` / `offset` filtering, ultra-wide `chat_header` OCR fix, Latin `I`/`l` & WeCom title resolution, and notification-session history fallback',
      zh: '侧栏 ISO 最后消息时间与按日/偏移筛选、超宽顶栏 OCR 裁剪修复、Latin `I`/`l` 与多词企微标题消歧及内置通知会话历史回退',
    },
    summary: {
      en: 'Adds ISO-normalized `last_message_date`, `last_message_at`, and 3-state `time_status` (`"parsed" | "unparsed" | "empty_in_ui"`), `offset` pagination, and pinned-zone-safe `last_active_on="YYYY-MM-DD"` filtering to `list_recent_chats` alongside tall-sidebar banded OCR and right-edge scrollbar noise stripping (#65, #68, #61); fixes `31:1` ultra-wide `chat_header` Vision OCR squashing and structured `window_capture_failed` / `search_window_unavailable` diagnostics (#66); closes Latin `I`/`l` OCR drift, leading CJK brackets, multi-word WeCom `@Org` (`@BC•Family x5`), interior `®` emoji lookalikes, and elided bracket candidate retries (#67); and adds automatic read-only `main_chat_pane` history fallback for built-in notification sessions like `"Weixin Team"` (#41).',
      zh: '为 `list_recent_chats` 新增 ISO 标准化 `last_message_date`、`last_message_at`、像素三态 `time_status`（`"parsed" | "unparsed" | "empty_in_ui"`）、`offset` 分页与防置顶区误早停的 `last_active_on="YYYY-MM-DD"` 按日筛选，并补齐高侧栏分段 OCR 与右缘滚动条噪点剥离（#65, #68, #61）；修复超宽窗口 `31:1` `chat_header` 横向压缩零文本框问题与结构化 `window_capture_failed` / `search_window_unavailable` 异常诊断（#66）；补齐无衬线 Latin `I`/`l` OCR 混淆、前导书名号/括号省略、含空格与中点的企微 `@Org`（`@BC•Family x5`）、内部 `®` 符号及未闭合括号省略候选重试（#67）；并为 `"Weixin Team"` 等无独立历史窗的内置通知会话新增主聊天面板只读分页回退（#41）。',
    },
    install: 'pip install -U wechat-mcp-server',
    groups: [
      {
        heading: {
          en: 'Sidebar ISO timestamps, 3-state `time_status`, `last_active_on` / `offset` pagination, and tall-sidebar OCR recovery (#65, #68, #61)',
          zh: '侧栏 ISO 最后消息时间、像素三态 `time_status`、`last_active_on` / `offset` 分页与高侧栏 OCR 修复（#65, #68, #61）',
        },
        items: [
          {
            en: 'Exposes `last_message_date` (`"YYYY-MM-DD" | null`), `last_message_at` (`"YYYY-MM-DD" | "YYYY-MM-DDTHH:MM" | null`), and `time_status` (`"parsed" | "unparsed" | "empty_in_ui"`) on every `list_recent_chats` row—using pixel contrast in the top-right timestamp slot to distinguish WeChat 4.2.2 summaryless single-line stubs (`"empty_in_ui"`, zero extra OCR) from missed timestamp ink (`"unparsed"` / `2x` micro-crop rescue OCR)—and adds `offset` / `next_offset` pagination plus two-phase pinned-zone-safe `last_active_on="YYYY-MM-DD"` filtering (`empty_time_count`, `unparsed_time_count`, `unknown_time_count`).',
            zh: '在 `list_recent_chats` 每行输出 `last_message_date`、`last_message_at` 与 `time_status`（通过右上角时间槽像素对比度门控区分微信 4.2.2 无本地缓存摘要的单行会话存根 `"empty_in_ui"` 与存在时间墨迹的 `"parsed"` / `"unparsed"` 局部 `2x` 补救 OCR），并新增 `offset` / `next_offset` 分页以及两阶段防置顶区误早停的 `last_active_on="YYYY-MM-DD"` 筛选（附 `empty_time_count`、`unparsed_time_count`、`unknown_time_count`）。',
          },
          {
            en: 'Slices tall sidebars (`> 620pt`) into overlapping `540pt` bands (triggering `2x` upscaling on `@1x` displays and preventing dropped rows on maximized windows), strips right-edge scrollbar hairline noise (`"Yesterday 21:18/"` -> `"Yesterday 21:18"`), supports day-first English dates (`"28 Dec"`), spaced separators, guarded numeric `O->0` / `I,l->1` repairs, white weekday labels on green selected rows, and case-insensitive cross-frame deduplication (`"saturday"` vs `"Saturday"`).',
            zh: '对高度 `> 620pt` 的高侧栏启用 `540pt` 重叠分段 OCR（在 `@1x` 显示器自动联动 `2x` 放大并消除最大化窗口漏行），剥离右侧滚动条细线尾噪（如 `"Yesterday 21:18/"` → `"Yesterday 21:18"`），支持日先月后英文日期（`"28 Dec"`）、分隔符空格、受限数值位 `O->0` / `I,l->1` 纠偏、绿底选中行亮白字星期剥离以及大小写无关跨帧去重（`"saturday"` vs `"Saturday"`）。',
          },
        ],
      },
      {
        heading: {
          en: 'Ultra-wide `chat_header` ink cropping, structured capture diagnostics, chat-title edge cases, and notification-session history fallback (#66, #67, #41)',
          zh: '超宽顶栏墨迹裁剪、结构化捕获异常、4 类标题消歧边界与内置通知会话主面板历史回退（#66, #67, #41）',
        },
        items: [
          {
            en: 'Crops ultra-wide `chat_header` regions (`1920pt+` windows) horizontally around foreground title ink (`<= 620pt`, inset clear of macOS top-window bevel highlights, with blank-column splitting and suffix-prefix overlap deduplication for `> 600pt` titles + `(N)` member counts) so header verification never squashes to `0` boxes, and replaces plain `RuntimeError` leaks from off-screen/transient window captures and missing `Cmd+F` popups with structured `window_capture_failed` and `search_window_unavailable` errors.',
            zh: '在 `1920pt+` 超宽窗口下按顶栏前景墨迹自动裁剪 `chat_header`（`<= 620pt` 且纵向内缩避开 macOS 窗口顶边高光条，超 `600pt` 长群名按空白列无损切分并去重合并、保留尾随 `(N)` 人数），消除 `31:1` 长宽比压缩导致的 `0` 框失配；并将离屏/瞬态窗口捕获失败与 `Cmd+F` 浮层缺失收敛为结构化 `window_capture_failed` 与 `search_window_unavailable`。',
          },
          {
            en: 'Adds context-guarded sans-serif Latin `I` <-> `l` OCR matching and `Cmd+F` fallback queries (`"手写Al-..."` <-> `"手写AI-..."`, preserving standalone `Team I` vs `Team L`), leading CJK wrapper elisions (`"《某某某…"`), multi-word/middle-dot WeCom `@Org` parsing (`"@BC•Family x5"`, `" ＠ "`, preserving `"FinNLP@ACL"`), interior `®` emoji-substitute matching, fullwidth/halfwidth bracket (`（`/`(`, `【`/`[`) & pre-unclosed-bracket fallback queries (`"<name>客服经理（此号…"`), and automatic read-only `main_chat_pane` backward paging in `search_chat_history(..., category="all")` for built-in notification sessions like `"Weixin Team"`. Thanks to `@pennnnnnnnnn` for reporting #65, #66, #67, #68, and follow-ups on #41 and #61.',
            zh: '新增受限无衬线 Latin `I` <-> `l` 混淆匹配与 `Cmd+F` 回退查询（修复 `"手写Al-..."` 匹配 `"手写AI-..."`，严格保护 `Team I` vs `Team L`）、前导书名号/括号 3 字省略、支持空格与中点的企微 `@Org` 拆分（`"@BC•Family x5"`、`" ＠ "`，保留 `"FinNLP@ACL"`）、内部 `®` 符号匹配、全半角括号互换及未闭合左括号前主干回退查询（`"<name>客服经理（此号…"`），并为 `"Weixin Team"` 等无独立历史窗但具备主消息画布的内置通知会话新增 `search_chat_history(..., category="all")` 主面板只读跨页回退（感谢 `@pennnnnnnnnn` 反馈 #65、#66、#67、#68 及 #41、#61 跟进验证）。',
          },
        ],
      },
    ],
  },
  {
    version: '2026.12.28.1',
    date: '2026-12-28',
    title: {
      en: 'Full-scan sidebar deduplication, background per-chat search & date-timeline fallbacks, WeCom header `@Org` verification, and screen-lock diagnostics',
      zh: '全量侧栏扫描去重、单聊历史窗口后台关键词与时间线降级、企微顶部栏 `@Org` 模糊核验及 macOS 锁屏检测',
    },
    summary: {
      en: 'Eliminates cross-frame stitch-boundary duplicates and colored WeCom glued timestamps in `list_recent_chats` full scans (#61), adds background `UniqueChatSearchMsgWindow` keyword fallback, mid-scroll `[true_top .. bottom]` sidebar recovery, and blurred WeCom `@Org` header canonicalization (#62), adds Frame-0 zero-popup date shortcuts and background reverse-chronological date scanning (#63), and detects macOS screen lock via `Quartz.CGSessionCopyCurrentDictionary()` (`screen_locked: true`).',
      zh: '彻底消除 `list_recent_chats` 全量侧栏扫描中的跨帧拼接边界重复与企微彩色 `@组织` 粘连时间戳（#61），为 `search_chat_history` 新增后台 `UniqueChatSearchMsgWindow` 关键词搜索降级、侧栏中段连续像素偏移回顶全扫与企微顶部栏彩色小字 `@组织` 模糊核验还原（#62），为历史日期筛选新增首屏免弹窗直出与后台逆序时间线降级（#63），并通过 `Quartz.CGSessionCopyCurrentDictionary()` 即时识别 macOS 锁屏状态（`screen_locked: true`）。',
    },
    install: 'pip install -U wechat-mcp-server',
    groups: [
      {
        heading: {
          en: 'Full-scan sidebar stitch deduplication, pre-scan top rewind, and colored WeCom timestamp peeling (#61)',
          zh: '全量侧栏扫描跨帧拼接去重、扫描前回顶校准与企微彩色尾标粘连时间戳剥离（#61）',
        },
        items: [
          {
            en: 'Rewinds a pre-scrolled WeChat sidebar to its true top before paged scanning, splits glued trailing timestamps after intra-line segment merging so orange/green WeCom `@Org` suffixes (`"汉庭杭….＠华住会 2025/12/10"`) cleanly separate `chat_name` and `time`, folds middle-dot OCR variants (`·` / `•` / `・` / `∙` / `‧` / `･` / `⋅`) and clipped trailing `@` / `@  Org` variants, and adds 1-outlier suffix-prefix overlap (`Tier 2a`), dropped-row gap anchors (`Tier 2b`), tall-window 14-row cold-start calibration, and sibling-safe cross-frame boundary deduplication (`1 <= j - i <= 24`, `1 <= abs(df) <= 2`).',
            zh: '在分页扫描前探测并将预滚过的侧栏回卷至真正顶部；合并行内分段后统一剥离尾部粘连时间（修复企微橙/绿色 `@组织` 与日期粘连如 `"汉庭杭….＠华住会 2025/12/10"`）；折叠中间点 OCR 变体（`·` / `•` / `・` / `∙` / `‧` / `･` / `⋅`）与截断 `@` 尾标；补齐 1 异常行跨帧重叠（Tier 2a）、丢行间距锚点对齐（Tier 2b）、高窗口 14 行冷启动校准容错以及带中文数字/天干地支/配对反义词/带圈序号兄弟群防误合并守卫的有界跨帧去重（保留同帧与远距离同名不同联系人）。',
          },
        ],
      },
      {
        heading: {
          en: 'Background per-chat search & date-timeline fallbacks, mid-scroll sidebar lookup, WeCom header `@Org` canonicalization, and screen-lock detection (#62, #63)',
          zh: '单聊历史窗口后台关键词与时间线降级、侧栏中段回顶查找、企微顶部栏 `@Org` 还原及锁屏诊断（#62, #63）',
        },
        items: [
          {
            en: 'Falls back to background `UniqueChatSearchMsgWindow` keyword typing whenever global `SearchMsgWindow` (`Cmd+F`) cannot acquire foreground focus, expands background sidebar scroll lookup to `16` steps with continuous-pixel mid-scroll `[true_top .. bottom]` recovery, verifies and canonicalizes blurred colored WeCom `@Org` header badges (`"饭团福利官 @仮因外变"` -> `"饭团福利官@饭团外卖"`), and wraps `UniqueChatSearchMsgWindow` self-activation in `activate_on_enter=False` so the user’s frontmost app is restored.',
            zh: '当全局 `SearchMsgWindow`（`Cmd+F`）无法获取前台焦点时自动降级至纯后台 `UniqueChatSearchMsgWindow` 关键词检索；将后台侧栏滚动查找扩展至 `16` 步并支持任意连续像素中段偏移回顶补扫完整 `[true_top .. bottom]`；新增点击后企微彩色小字 `@组织` 低对比模糊核验与规范化还原（如 `"饭团福利官 @仮因外变"` → `"饭团福利官@饭团外卖"`），并用 `activate_on_enter=False` 租约包裹 `UniqueChatSearchMsgWindow` 自激活以恢复用户原前台应用。',
          },
          {
            en: 'Resolves top-screen date ranges in `O(1)` without opening `Select send date`, falls back to background reverse-chronological timeline scanning (`oldest_first`) when the foreground calendar popup is unavailable (tolerating blinking `|` search-bar carets), and detects locked macOS sessions via `Quartz.CGSessionCopyCurrentDictionary()` to skip futile activation retries and report `screen_locked: true` + an unlock `hint`. Thanks to `@pennnnnnnnnn` for reporting #61, #62, and #63.',
            zh: '日期区间完全落在首屏时免开 `Select send date` 日历弹窗直出结果，日历弹窗不可用时自动降级为纯后台逆序时间线扫描并翻转为 `oldest_first`（同时兼容搜索框闪烁光标 `|` 的 OCR 识别），并通过 `Quartz.CGSessionCopyCurrentDictionary()` 即时检测 macOS 锁屏会话，跳过无效激活重试并在确需前台弹窗时返回 `screen_locked: true` 与解锁 `hint`（感谢 `@pennnnnnnnnn` 反馈 #61、#62 与 #63）。',
          },
        ],
      },
    ],
  },
  {
    version: '2026.12.28',
    date: '2026-12-28',
    title: {
      en: 'Non-chat sidebar folder guards, CJK/WeCom/emoji title hardening, strict FIFO GUI queuing, and deep history pagination',
      zh: '侧栏非会话折叠夹守卫、简繁/企微/Emoji 标题容错加固、严格 FIFO 公平锁排队与深层历史分页扩容',
    },
    summary: {
      en: 'Resolves cross-call sidebar folder jumps, CJK/emoji chat-title mismatches, concurrent queue barging, and deep pagination truncation (#58, #59): filters WeChat sidebar aggregator folders (`"Minimized Groups"` / `"Official Accounts"` / `"Service Accounts"`, including narrow-column elided prefixes), auto-exits folder sub-views via `<` Back, and fails fast with `error_code="not_a_chat_session"`; folds Traditional/Simplified & `@1x` confusable CJK strokes alongside WeCom `@Organization` suffixes and `<non-alnum>.` interior-emoji elided titles; replaces polling `RLock` acquisition with a strict arrival-order `_FairReentrantLock` and navigation cancellation cleanup; and scales `search_chat_history` / `search_chat_messages` scroll budgets dynamically with `offset + limit`.',
      zh: '修复跨调用误入侧栏折叠夹、简繁/企微/Emoji 群名匹配失稳、并发锁插队饥饿以及深层分页截断问题（#58, #59）：自动过滤微信侧栏非会话聚合入口（`"折叠的群聊"` / `"公众号"` / `"服务号"` 及其窄列省略前缀）、误处子视图时自动点击 `<` 退回并在全工具入口快速返回 `error_code="not_a_chat_session"`；新增简繁异体与 `@1x` 笔画近形字折叠、企业微信 `@组织` 尾标容错与内部 Emoji 省略前缀恢复；将轮询式 `RLock` 升级为严格按到达顺序唤醒的 `_FairReentrantLock` 并补齐导航循环取消清理；按 `offset + limit` 动态扩展 `search_chat_history` 与 `search_chat_messages` 滚屏预算。',
    },
    install: 'pip install -U wechat-mcp-server',
    groups: [
      {
        heading: {
          en: 'Non-chat sidebar folder guards, passive row routing, and CJK / WeCom / interior-emoji title matching (#58)',
          zh: '侧栏非会话折叠夹守卫、被动行点击路由与简繁 / 企微 / 内部 Emoji 标题匹配加固（#58）',
        },
        items: [
          {
            en: 'Filters non-chat sidebar aggregator folders (`"Minimized Groups"` / `"折叠的群聊"`, `"Official Accounts"` / `"公众号"`, `"Service Accounts"` / `"服务号"`, including narrow-column elided prefixes like `"Official Ac..."` and `"Minimized G..."`) from `list_recent_chats` and sidebar click targets, recovers out of `< Minimized Groups` sub-views before reading or navigating, rejects folder targets across all chat tools with `error_code="not_a_chat_session"`, wraps sidebar clicks in `passive_click_context()`, and isolates `search_chat_history` against reusing a sibling chat’s open `UniqueChatSearchMsgWindow` on elided requests.',
            zh: '从 `list_recent_chats` 与侧栏点击目标中剔除非会话聚合入口（`"折叠的群聊"` / `"Minimized Groups"`、`"公众号"` / `"Official Accounts"`、`"服务号"` / `"Service Accounts"` 及 `"Official Ac..."` 等窄列省略形式），侧栏停留在折叠子视图时先点击 `<` 退回顶层，所有会话工具统一以结构化 `error_code="not_a_chat_session"` 拒绝折叠夹名称，侧栏点选改用 `passive_click_context()` 被动后台点击，并禁止省略号请求在 `search_chat_history` 中误复用同前缀兄弟会话已打开的「查找聊天内容」窗口。',
          },
          {
            en: 'Adds Traditional/Simplified and Vision `@1x` glyph-similarity folding (`華/华`, `檳/槟`, `横/槟`, `窖/客`, `豆/夏`, etc.), trailing WeCom `@Organization` badge tolerance (including split-space `@ Org` tokens), and `<non-alnum>.` interior-emoji elided recovery (`"灰猫钱庄百美金$."` -> `"灰猫钱庄 s美金→RMB"`) with 4-CJK-head `Cmd+F` fallback queries.',
            zh: '支持简繁异体与 Vision `@1x` 低清笔画近形字等价折叠（如 `華/华`、`檳/槟`、`横/槟`、`窖/客`、`豆/夏` 等）、企业微信 `@组织` 蓝橙尾标容错（含 `@ 组织` 分词空格）以及 `<非字母数字>.` 内部 Emoji 截断恢复（如 `"灰猫钱庄百美金$."` 匹配 `"灰猫钱庄 s美金→RMB"`），并在截断串全局搜索无候选时自动回退至前 4 个汉字前缀重试。',
          },
        ],
      },
      {
        heading: {
          en: 'Strict FIFO GUI lock queuing, navigation cancellation cleanup, and `offset`-scaled pagination (#59)',
          zh: '严格 FIFO GUI 锁排队、导航循环取消清理与随 `offset` 动态扩容的历史分页（#59）',
        },
        items: [
          {
            en: 'Replaces polling `RLock.acquire(blocking=False)` in `_WECHAT_GUI_LOCK` with a condition-queued `_FairReentrantLock` enforcing strict FIFO execution without waiter barging or starvation, immediately dropping cancelled waiters and dismissing any open `Cmd+F` `layer=3` search dropdown under `uninterruptible_cleanup()` when a request is cancelled mid-navigation.',
            zh: '将 `_WECHAT_GUI_LOCK` 的非阻塞轮询抢锁替换为基于条件队列的 `_FairReentrantLock`，严格按请求到达顺序 FIFO 唤醒、彻底消除并发插队饥饿，中途超时的排队请求即刻出队交棒，并在侧栏滚屏与 `Cmd+F` 搜索循环中补齐 `check_cancelled()` 检查点与 `uninterruptible_cleanup()` 搜索浮层自动收起。',
          },
          {
            en: 'Scales scroll budgets dynamically with `offset + limit` across `search_chat_history` and `search_chat_messages` so follow-up pages (`offset >= 100`) on active groups do not prematurely truncate, tracks `scan_truncated` (`oldest_scanned_date` / `newest_scanned_date`) across both `newest_first` and calendar `oldest_first` timelines, prevents `has_more=True` on empty pages, and deduplicates top sidebar sub-blocks after cold-start scroll calibration. Thanks to `@pennnnnnnnnn` for reporting #58 and #59.',
            zh: '在 `search_chat_history` 与 `search_chat_messages` 中按 `offset + limit` 动态扩展滚屏预算，避免活跃群聊翻到深层分页（如 `offset >= 100`）时提前截断或返回空页，在倒序与日历正序时间线下准确上报 `scan_truncated`（及 `oldest_scanned_date` / `newest_scanned_date`）且空页绝不误报 `has_more=True`，同时消除 `list_recent_chats` 冷启动滚轮极性标定回顶少露一行导致的顶栏会话重复（感谢 `@pennnnnnnnnn` 反馈 #58 与 #59）。',
          },
        ],
      },
    ],
  },
  {
    version: '2026.12.27',
    date: '2026-12-27',
    title: {
      en: 'Docked 4-pane split-view support, `screencapture -l` child-union cropping, inline edit focus gate, and Moments & search hardening',
      zh: '4 栏右侧停靠分屏支持、`screencapture -l` 父子联合帧自动裁剪、内联编辑焦点门禁及朋友圈与搜索加固',
    },
    summary: {
      en: 'Hardens WeChat 4.2.2 on macOS 27+ across 4-pane right-hand docked split-view, Light Mode, `1x` displays, and background window routing (#51–#56): auto-crops parent+child union frames returned by `/usr/sbin/screencapture -x -o -l` back to exact child menu/popover bounds, adds `MainWindowLayout.docked_panel` for docked browser (`read_chat_link`) and Moments split-view (`read_moments` / `interact_moment`), gates `edit_contact_info` & `edit_group_chat_info` behind `#07C160` inline focus verification with automatic `Edit Contact` modal escalation and read-back verification, supports direct Self Profile Card `Moments` entry and `<` Back unwind without closing `Moments`, and prevents blank-frame skips and templated-message deduplication collapses in `search_chat_messages`.',
      zh: '针对 macOS 27+ 与 WeChat 4.2.2 全面加固 4 栏右侧分屏、浅色模式、`1x` 显示器与后台路由交互（#51–#56）：自动检测并将 `/usr/sbin/screencapture -x -o -l` 抓取子菜单/浮层时合成的父子联合帧裁剪回精确子窗口 `bounds`，新增 `MainWindowLayout.docked_panel` 支持右侧停靠浏览器（`read_chat_link`）与朋友圈分屏（`read_moments` / `interact_moment`），为 `edit_contact_info` 与 `edit_group_chat_info` 增加输入前 `#07C160` 内联焦点校验、「编辑联系人」模态框自动升级与提交后读回核验，支持封面头像个人资料卡直进「朋友圈」及无损 `<` 返回，并修复 `search_chat_messages` 首帧未绘制盲滚漏检与相似模板消息跨屏误合并。',
    },
    install: 'pip install -U wechat-mcp-server',
    groups: [
      {
        heading: {
          en: '`screencapture -l` child-union cropping, 4-pane `docked_panel` split-view, and context-menu classification (#52, #53)',
          zh: '`screencapture -l` 父子联合帧裁剪、4 栏 `docked_panel` 停靠分屏与右键菜单分类（#52, #53）',
        },
        items: [
          {
            en: 'Detects when macOS 27+ `/usr/sbin/screencapture -x -o -l` composites a parent+child union frame for attached context menus or `layer=3` popovers and crops the `CGImage` back to `@1x`/`@2x` child bounds before OCR; strips trailing submenu chevrons (`"Open With..>"`, `›`, `▸`) in `matches_menu_label` and evaluates row-merged menu lines in `classify_media_context_menu` so Light-Mode and background `download_chat_media` calls classify menus reliably.',
            zh: '自动检测 macOS 27+ `/usr/sbin/screencapture -x -o -l` 对附着右键菜单或 `layer=3` 浮层返回的父子联合帧并在 OCR 前按 `@1x`/`@2x` 裁剪回子窗口 `bounds`；在 `matches_menu_label` 中剥离尾部子菜单展开箭头（`"Open With..>"`、`›`、`▸`）并在 `classify_media_context_menu` 中联合评估同行合并文本，确保浅色模式与后台下 `download_chat_media` 稳定识别文件/图片菜单。',
          },
          {
            en: 'Extends `MainWindowLayout` with `docked_panel` (`>= 355pt` right-hand splitters) and `crop_window_snapshot`, enabling `read_chat_link` to open, crop, scroll, and extract `Copy Link` URLs and rendered articles inside WeChat 4.2.2’s right-hand docked browser panel (`safe_max_x = max(60.0, w - 84.0)`) with foreground open retry and `main_wid`-safe cleanup.',
            zh: '在 `MainWindowLayout` 中新增 `docked_panel`（`>= 355pt` 右侧全高分栏）与 `crop_window_snapshot`，使 `read_chat_link` 原生支持在 WeChat 4.2.2 主窗口右侧停靠浏览器面板内打开、裁剪、滚屏并提取「复制链接」URL 与正文（适配固定右侧 `[Q, ↗]` 工具栏与后台未打开时的前台点击重试，且绝不向主窗口发送 `Cmd+W`）。',
          },
        ],
      },
      {
        heading: {
          en: 'Two-column profile targeting, inline focus gate, Moments in-place/split-view albums, and templated search pagination (#51, #54, #55, #56)',
          zh: '联系人双列值格聚焦门禁、朋友圈原地/分屏相册导航与模板化搜索分页对齐（#51, #54, #55, #56）',
        },
        items: [
          {
            en: 'Targets right-column `Remark` value cells on WeChat 4.2+ two-column Contact Profile Cards, verifies active inline editing (`#07C160` focus ring / scrollbar-excluded field activation + main chat composer AX focus veto) before typing or pressing `Return`, auto-escalates non-editable cards via passive menu click to the `Edit Contact` modal dialog, and verifies persistence via post-commit OCR read-back (`edit_verification_failed`).',
            zh: '支持 WeChat 4.2+ 双列联系人资料卡右侧「备注」值格精准点击，在输入与回车前强制校验内联编辑态激活（`#07C160` 绿框/剔除右侧浮层滚动条后的字段像素变化 + 主聊天输入框 AX 焦点否决），不可内联编辑时以被动菜单点击自动升级至「设置备注和标签」模态框，并通过提交后 OCR 读回校验结果（`edit_verification_failed`），杜绝失焦误发聊天消息。',
          },
          {
            en: 'Clicks `Moments` directly when the timeline cover avatar opens the Self Profile Card, supports `in_place_moments` (traffic-light-immune change detection and up-to-3-level `<` Back unwind) and `docked_panel` albums, fences embedded Moments timelines to `effective_pane_right`, defers bottom-clipped matching posts lacking `dots_rect` by 1 scroll step, separates `like`/`unlike` (`48pt`) vs `comment` (`155pt`) headroom with overshoot rewind, and relaxes Light-Mode `1x` `••` / `#576B95` thresholds.',
            zh: '在时间线封面头像弹出个人资料卡时直接后台点击卡内「朋友圈」进入本人相册，新增 `in_place_moments`（排除标题栏红绿灯伪变化、结束时按最多 3 层 `<` 原路退回而不关闭独立朋友圈窗口）与 `docked_panel` 相册模式，通过 `effective_pane_right` 隔离右侧分屏，对底部截断未露出 `••` 的匹配动态延后一帧计数，按点赞（`48pt`）与评论（`155pt`）区分底部余量并支持上沿过冲自动回滚，同时放宽浅色模式 `1x` `••` 与 `#576B95` 钢蓝阈值。',
          },
          {
            en: 'Polls `SearchMsgDetailView` for initial content render before scrolling in `search_chat_messages`, normalizes right-edge `"O3:14" -> "03:14"` timestamps, and vetoes non-confusable digit/enumerator replacements (`#1` vs `#2`) across both `fuzzy_prefix_reveal` and full-body pagination alignment so distinct templated messages never collapse. Thanks to `@pennnnnnnnnn` for reporting #51–#56.',
            zh: '在 `search_chat_messages` 首次滚动前轮询等待 `SearchMsgDetailView` 完成首帧渲染，修正右边缘 `"O3:14" -> "03:14"` 时间戳识别，并在 `fuzzy_prefix_reveal` 与全文跨页拼接中统一拦截非易混数字/序号替换（如 `#1` vs `#2`），配合同帧共存排斥避免相似模板消息跨页误合并（感谢 `@pennnnnnnnnn` 反馈 #51–#56）。',
          },
        ],
      },
    ],
  },
  {
    version: '2026.12.26.2',
    date: '2026-12-26',
    title: {
      en: 'Transient global search popup guards, collapsed `<550pt` search routing, and guarded background sidebar `SLPS` retry',
      zh: '全局搜索瞬态弹窗存活校验、`<550pt` 折叠窄窗双浮层路由与后台侧栏 `SLPS` 守卫补点',
    },
    summary: {
      en: 'Integrates and hardens community PR #48 across macOS 15–27 and WeChat 4.2.1: revalidates `hidesOnDeactivate` `layer=3` global search popovers across discovery, capture, scroll calibration, and selection clicks (`search_interrupted` on focus loss), cuts English `File Transfer` search lookup latency by ~2.9× by stopping downward scroll at `"Chat History"` / `"Internet search results"`, separates `<550pt` collapsed floating search input bars (down to WeChat 4.2.1’s `484pt` / `60pt` avatar sidebar) from results dropdowns so queries never leak into the chat composer, and restores a single guarded background `SLPS` retry click after `Escape` so routine sidebar switches stay 100% in the background.',
      zh: '合入并全面加固社区 PR #48（覆盖 macOS 15–27 与 WeChat 4.2.1）：对 `hidesOnDeactivate` `layer=3` 全局搜索浮窗在发现、截屏、滚轮标定与点击全链路做存活与焦点重校验（中途失焦快速返回结构化 `search_interrupted`），在联系人/群聊查找遇到「聊天记录」或「网络查找」分区时提前终止下滚（英文界面 `File Transfer` 搜索耗时降低约 2.9×、零冗余滚屏），按几何位置隔离 `<550pt` 折叠顶部搜索输入条（支持 WeChat 4.2.1 `484pt` / `60pt` 折叠头像栏）与结果下拉框以严防搜索词误入聊天输入框，并在 `Escape` 关弹窗后提供单次守卫式后台 `SLPS` 补点使常规侧栏切窗全程留在后台。',
    },
    install: 'pip install -U wechat-mcp-server',
    groups: [
      {
        heading: {
          en: 'Transient `layer=3` search popover revalidation, three-state `get_search_list`, and fast section cutoff',
          zh: '瞬态 `layer=3` 搜索浮窗重校验、`get_search_list` 三态分离与非会话分区快速截断',
        },
        items: [
          {
            en: 'Re-resolves transient global search popovers (`_live_search_popup` / `_read_search_popup` / `ScreenTarget.search_popup_id`) before capture, scroll calibration, and selection clicks, surfacing a structured `search_interrupted` error when focus shifts away instead of failing on an expired `CGWindowID`. Thanks to `@LeslieTheMagicStone` for contributing PR #48.',
            zh: '在截屏、滚轮极性标定与点击结果前实时重解析全局搜索浮窗（`_live_search_popup` / `_read_search_popup` / `ScreenTarget.search_popup_id`），用户中途切走焦点时立即返回结构化 `search_interrupted` 而不再抛出悬空 `CGWindowID` 截屏异常（感谢 `@LeslieTheMagicStone` 贡献 PR #48）。',
          },
          {
            en: 'Stops downward search-popover scrolling once `"Chat History"` or `"Internet search results"` headers appear, normalizes `1x`-display Apple Vision `sf→st` (`"File Transter"`) reads, and separates `get_search_list` across focus loss (`search_interrupted`), `<85pt` `"No results found"` short dropdowns (including asynchronous `>=85pt → 64–68pt` shrink, preserving emoji fallback queries, `chat_not_found`, and `search_entry_not_found` contracts), and missing popovers.',
            zh: '在联系人与群聊搜索遇到「聊天记录」或「网络查找」表头时立即停止无效下滚，归一化 `1x` 外接屏 `"File Transfer"` 的 Vision `sf→st` 连字识别，并将 `get_search_list` 精确分离为失焦（`search_interrupted`）、`<85pt` 无结果短下拉框（含 `>=85pt → 64–68pt` 异步收缩兼容，完整保留 emoji 去噪回退、`chat_not_found` 与 `search_entry_not_found` 契约）及真无弹窗三态。',
          },
        ],
      },
      {
        heading: {
          en: 'Collapsed `<550pt` dual-overlay routing, zero-green wide focus, and guarded background sidebar `SLPS` retry',
          zh: '`<550pt` 折叠窄窗双浮层路由、宽窗零绿框聚焦与后台侧栏 `SLPS` 守卫补点',
        },
        items: [
          {
            en: 'Separates collapsed floating top search input bars (`y <= main_bounds.y + 14`) from dropdown results popovers (`height >= 85` or `y > main_bounds.y + 14`), extends layout detection down to WeChat 4.2.1’s `484pt` (`60pt` avatar sidebar) minimum width, supports Stage-2 search-pill clicks on wide windows with empty Recent Searches (`0` green pixels), and fails closed (`search_window_unavailable`) in collapsed mode rather than typing into the chat composer.',
            zh: '几何分离折叠顶部搜索输入浮条（`y <= main_bounds.y + 14`）与结果下拉浮层（`height >= 85` 或 `y > main_bounds.y + 14`），将主窗口布局检测下限扩展至 WeChat 4.2.1 的 `484pt`（`60pt` 折叠头像栏），兼容宽窗清空最近搜索后的 `0` 绿像素直点聚焦，并在折叠浮条缺失时严格失败关闭（`search_window_unavailable`），绝不误写聊天发送框。',
          },
          {
            en: 'Adds target-scoped `invalidate_slps_focus(pid, window_id)` (preserving cross-window `active=False` deactivation) and restores a single guarded background `SLPS` retry click (zero extra OCR on stationary sidebars, OCR re-location when incoming messages shift rows, and `layer > 0` overlay occlusion guards), plus covered-window `AXRaise` header recheck and strict post-search `poll_until` header verification.',
            zh: '新增同窗限定的 `invalidate_slps_focus(pid, window_id)`（保留异窗 `active=False` 退焦）与单次守卫式后台 `SLPS` 补点（静止侧栏零额外 OCR、新消息顶行自动重定位、`layer > 0` 浮层遮挡守卫），配合全遮挡窗口 `AXRaise` 顶栏复查与搜索点选后顶栏轮询严格核验（兼容无输入框内置会话与窄顶栏省略号，误点相邻会话严格失败关闭）。',
          },
        ],
      },
    ],
  },
  {
    version: '2026.12.26.1',
    date: '2026-12-26',
    title: {
      en: 'Reliable `Select send date` calendar popup, cross-year/month `1x` OCR, and reused history filter-chip reset',
      zh: '「选择发送日期」日历弹窗稳定性、跨年月 `1x` 窄弹窗 OCR 与复用历史窗筛选标签重置',
    },
    summary: {
      en: 'Hardens `search_chat_history` date-range and category filtering on WeChat 4.2.1 across non-focused floating windows, `1x` external monitors, and macOS Stage Manager: handles `<50ms` immediate calendar popup auto-close on day click with zero stale `CGWindow` captures, borrows a Stage-Manager-aware foreground lease to open `Select send date` reliably when another app is frontmost, fixes cross-year/month dropdown selection and isolated single-digit month (`1..9` / `1月..9月`) OCR on `1x` displays, resolves per-row dates under single-sticky-banner multi-day viewports, and clears active filter chips on reused history windows via passive background clicks.',
      zh: '全面加固 WeChat 4.2.1 在非焦点浮动窗口、`1x` 外接显示器及 macOS 台前调度（Stage Manager）下的 `search_chat_history` 日期区间与分类筛选：兼容点击活跃日期后 `<50ms` 瞬态自动关闭日历弹窗并彻底消除悬空 `CGWindow` 截图报错，按台前调度状态借用前台租约确保其他应用处于前台时稳定弹出「选择发送日期」，修复跨年月下拉菜单被动点击与 `1x` 屏幕下孤立个位数月份（`1..9` / `1月..9月`）OCR 漏识，解决单粘性顶栏跨日视口逐行日期归属，并支持在后台被动点击 `×` 清理复用历史窗口中的筛选 chip。',
    },
    install: 'pip install -U wechat-mcp-server',
    groups: [
      {
        heading: {
          en: 'Zero-stale-capture dual-mode calendar commit & Stage-Manager-aware foreground lease',
          zh: '零悬空截图双态日历提交与台前调度感知前景租约',
        },
        items: [
          {
            en: 'Verifies live `WindowServer` presence before every transient `Select send date` (`layer=3`) and Year/Month dropdown (`layer=21`) capture (with TOCTOU race guards and layer-aware occlusion checks), cleanly handling both WeChat 4.2.1’s `<50ms` auto-commit close on active day click and persistent `OK`-button dialogs without `CGWindowListCreateImage` failures or click-through.',
            zh: '在每次截取瞬态「选择发送日期」弹窗（`layer=3`）与年/月下拉菜单（`layer=21`）前实时校验 `WindowServer` 存活与层级遮挡（含并发关闭 TOCTOU 防护），同时兼容 WeChat 4.2.1 点击活跃日期 `<50ms` 自动提交销毁与常驻 `OK` 确认按钮两种形态，彻底消除已销毁窗口截图异常与穿透误点。',
          },
          {
            en: 'Borrows a typing-pause-guarded `require_foreground_session` to open WeChat’s `Qt::Popup` `Select send date` dialog reliably when another app is frontmost: releases focus immediately after day selection when Stage Manager is off so timeline scrolling continues in the background, or holds the lease on `session_stack` until cleanup when Stage Manager (`com.apple.WindowManager` `GloballyEnabled`) is active so the history window is not re-shelved mid-scan.',
            zh: '当其他应用位于前台时借用受输入停顿保护的 `require_foreground_session` 稳定打开微信 `Qt::Popup` 日历弹窗：台前调度关闭时选定日期后立即归还前台焦点并在后台滚动时间线；台前调度开启时将租约保持在 `session_stack` 直至收尾恢复主窗口，防止归还焦点瞬间历史窗口被重新折叠回侧栏缩略条。',
          },
        ],
      },
      {
        heading: {
          en: 'Cross-year/month `1x` dropdown OCR, sticky-banner multi-day viewports, and background chip reset',
          zh: '跨年月 `1x` 下拉菜单 OCR、单粘性横幅跨日视口解析与后台筛选标签清理',
        },
        items: [
          {
            en: 'Opens Year/Month dropdowns via passive window-routed clicks (preserving parent window key focus), `2x`-upscales narrow `1x` popup captures (`<260×600 px`), adds row-anchored fallback OCR for isolated single-digit months (`1..9` / `1月..9月`), and handles single-active-year and single-active-month chats cleanly.',
            zh: '改用被动窗口定向点击打开年/月下拉框（保留父窗口 key focus 防止 `Qt::Popup` 自动收起），对 `<260×600 px` 的 `1x` 窄弹窗自动 `2x` 放大，为孤立个位数月份（`1..9` / `1月..9月` 表头与下拉项）提供行锚定合并回退，并妥善处理单活跃年/单活跃月会话边界。',
          },
          {
            en: 'Resolves per-row dates accurately when a bottom-clamped or multi-screen `Date` timeline viewport spans multiple calendar days under a single sticky `YYYY-MM-DD` header, and resets reused per-chat history windows by passively clicking `×` on active category/`Date` filter chips with bounded scroll-to-top convergence checks.',
            zh: '修复 `Date` 视图在单粘性 `YYYY-MM-DD` 顶栏下跨日同屏（如底部视口夹紧或跨屏翻页）时的逐行日期解析，并在复用已打开历史窗口时通过后台被动点击 `×` 清除全部 7 类中英文筛选 chip 及校验有界回顶收敛状态。',
          },
        ],
      },
    ],
  },
  {
    version: '2026.12.26',
    date: '2026-12-26',
    title: {
      en: 'Stage Manager side-strip thumbnail and off-screen `Search Chat History` window recovery',
      zh: '台前调度（Stage Manager）侧栏缩略态与离屏记忆「查找聊天内容」窗口自动恢复',
    },
    summary: {
      en: 'Recovers `search_chat_history` when WeChat opens or reuses a per-chat `Chat history of "<chat>"(N)` window (`UniqueChatSearchMsgWindow`) that is shelved in a macOS Stage Manager side strip (`~62..80 × 99..124 pt`, e.g. `69×119` at negative `X`), minimized to the Dock, or parked at an off-screen position left behind by a disconnected monitor. Combines selective `32×32 pt` window discovery, 1-to-1 `_AXUIElementGetWindow` `CGWindowID <-> AXWindow` binding, and a two-tier expansion state machine (zero-focus-steal background display normalization + `AXRaise`, falling back to a session-scoped foreground lease when another app owns the single display’s Stage Manager stage).',
      zh: '修复 `search_chat_history` 在单会话「查找聊天内容」窗口（`UniqueChatSearchMsgWindow`）被 macOS 台前调度（Stage Manager）收纳进侧栏缩略条（`~62..80 × 99..124 pt`，如负 X 处的 `69×119`）、最小化至程序坞或因拔除外接屏停留在屏幕外时超时报错 `history_window_unavailable` 的问题。结合 `32×32 pt` 定向窗口发现、`_AXUIElementGetWindow` 1 对 1 窗口绑定与两级展开状态机（优先后台零抢焦点移屏与 `AXRaise` 展开，单屏被其他前台应用独占台前时自动升级为会话期受控前景租约并在收尾归还焦点）。',
    },
    install: 'pip install -U wechat-mcp-server',
    groups: [
      {
        heading: {
          en: 'Selective `32×32 pt` discovery, 1-to-1 `AXWindow` binding, and two-tier Stage Manager / off-screen expansion',
          zh: '`32×32 pt` 定向缩略窗发现、`AXWindow` 精确绑定与两级缩略/离屏展开状态机',
        },
        items: [
          {
            en: 'Exempts per-chat `Search Chat History` titles from `list_wechat_windows`’s `120×80 pt` generic threshold down to `32×32 pt` (with controlled `AXWindows` fallback discovery for Dock-minimized, off-Space, or `kCGWindowName`-lagging windows) and binds `CGWindowID` to `AXUIElement` 1-to-1 via PyObjC `_AXUIElementGetWindow` so header `[💬...]` clicks catch `69×119` thumbnails on the first poll without falling back to `Chat Info`.',
            zh: '在 `list_wechat_windows` 中对单会话历史窗口标题豁免 `120×80 pt` 通用门槛至 `32×32 pt`（辅以受控 `AXWindows` 兜底识别程序坞最小化、跨桌面空间或 `kCGWindowName` 同步滞后的窗口），并通过 PyObjC `_AXUIElementGetWindow` 建立 `CGWindowID` 与 `AXUIElement` 的精确绑定，点击顶栏 `[💬...]` 后首轮即命中 `69×119` 缩略窗而不再误入「聊天信息」抽屉回退。',
          },
          {
            en: 'Adds `ensure_window_capturable`: Stage 1 unminimizes, moves off-screen or cross-display `AXPosition` onto the main WeChat window’s active display, issues `AXRaise`, and waits for Stage Manager’s zoom animation to settle with zero focus steal; Stage 2 borrows a typing-pause-guarded `require_foreground_session` (`focus_frontmost_window` + `AXRaise`) when another app owns the single display’s stage, protects mid-scan refreshes against re-shelving, restores `Weixin` under `AppWindowGroupingBehavior=0`, and logs privacy-redacted window geometry diagnostics on failure.',
            zh: '新增 `ensure_window_capturable` 两级恢复：Stage 1 在后台零抢焦点下取消最小化、将离屏或跨屏坐标移回主窗口所在活跃屏幕并执行 `AXRaise`、等待缩放动画收敛后截屏；单屏被其他前台应用占据台前时自动升级 Stage 2 受控前景租约（`focus_frontmost_window` + `AXRaise`），全流程防护扫描中途重折叠、在 `AppWindowGroupingBehavior=0` 下自动恢复主窗展开，并在失败时输出隐私脱敏的候选窗口几何诊断日志。',
          },
        ],
      },
    ],
  },
  {
    version: '2026.12.25.2',
    date: '2026-12-25',
    title: {
      en: 'Direct header `Search Chat History` button and built-in session (`File Transfer`) category & date filtering',
      zh: '顶栏「查找聊天内容」图标直达打开与内置会话（文件传输助手）分类及日期筛选',
    },
    summary: {
      en: 'Detects and clicks WeChat 4.x’s chat-header `[💬...]` `Search Chat History` speech-bubble button directly in background routed mode, opening `UniqueChatSearchMsgWindow` in one passive click (~0.3s, saving ~1.5s of `Chat Info` drawer opening and OCR on every chat) and unlocking full `Select send date` date-range browsing and `files` / `media` / `links` / `music` / `mini_programs` / `channels` category filtering on drawerless built-in sessions such as `"File Transfer"`. Also hardens Retina 2x thin tab-bar OCR against 180° orientation flips.',
      zh: '支持在后台窗口定向模式下直接识别并点击微信 4.x 会话顶栏的 `[💬...]`「查找聊天内容」气泡图标，单次被动点击（约 0.3s，省去每次约 1.5s 的「聊天信息」抽屉开关与 OCR）直达 `UniqueChatSearchMsgWindow`，解锁「文件传输助手」等无抽屉内置会话的完整「按日期查找」区间浏览与 `files` / `media` / `links` / `music` / `mini_programs` / `channels` 分类检索，并修复 Retina 2x 窄标签条在 Vision OCR 中的 180° 倒置翻转问题。',
    },
    install: 'pip install -U wechat-mcp-server',
    groups: [
      {
        heading: {
          en: 'Direct chat-header `[💬...]` button detection & built-in session history filtering',
          zh: '会话顶栏 `[💬...]` 气泡图标像素识别与内置会话全量历史筛选',
        },
        items: [
          {
            en: 'Adds Dark/Light Mode pixel-cluster detection for the `18×16pt` `[💬...]` speech-bubble + `7pt` gap + `6×4pt` `⌄` chevron control across 1-, 2-, and 3-slot chat headers (with left-whitespace and right-neighbor gap guards, and overlap exclusion in `detect_chat_header_more_button`), falling back to the `Chat Info` (`...`) drawer only when the header button is absent.',
            zh: '新增适配深浅色模式及 1/2/3 槽位顶栏的 `18×16pt` `[💬...]` 气泡 + `7pt` 间距 + `6×4pt` `⌄` 箭头像素聚类检测（含左侧留白、右侧邻距边界校验及与 `...` 更多按钮的互斥排除），仅在顶栏无该图标时回退至「聊天信息」抽屉路径。',
          },
          {
            en: 'Enables `search_chat_history` category tabs and empty-query `date_from` / `date_to` `Select send date` calendar browsing on `"File Transfer"` and other drawerless built-in sessions that expose `[💬...]`, and OCRs the full upright header chrome (`_ocr_top_chrome_boxes`) so short 5-letter Retina 2x tab labels (`Music`, `Links`) are never flipped upside-down by Apple Vision.',
            zh: '为「文件传输助手」等具备顶栏 `[💬...]` 图标的无抽屉内置会话全面开通分类标签筛选与无关键词 `date_from` / `date_to` 日历区间浏览，并改为对完整正向顶栏区域执行 OCR（`_ocr_top_chrome_boxes`），消除 Retina 2x 窄条裁剪下 `Music`、`Links` 等 5 字母英文标签被 Apple Vision 180° 倒置识别的问题。',
          },
        ],
      },
    ],
  },
  {
    version: '2026.12.25.1',
    date: '2026-12-25',
    title: {
      en: '`search_chat_history` category & date-range filtering, and emoji-bearing chat title matching',
      zh: '新增 `search_chat_history` 分类与日期区间检索，加固带首尾 emoji 会话名识别匹配',
    },
    summary: {
      en: 'Adds the 15th read-only MCP tool `search_chat_history` to browse or filter any conversation by `YYYY-MM-DD` date range (`Select send date` calendar picker, `oldest_first` single-day / multi-day digests even without a keyword) and WeChat `Search Chat History` category tabs (`files`, `media`, `links`, `music`, `mini_programs`, `channels`), with an automatic zero-chat-switch `SearchMsgWindow` fast path for `category="all"` keyword searches. Hardens emoji-bearing chat name resolution across all tools via `in_box` vs `outside_box` color-emoji pixel-edge verification, true Unicode window-title extraction, and two-stage `Cmd+F` stem fallback while strictly protecting numbered sibling groups.',
      zh: '新增第 15 个只读工具 `search_chat_history`，支持按 `YYYY-MM-DD` 日期区间（驱动微信「按日期查找」日历选择器，无关键词亦可按 `oldest_first` 正序拉取单日或多日全部消息）及分类标签（`files`、`media`、`links`、`music`、`mini_programs`、`channels`）检索会话记录，并在 `category="all"` 非空关键词场景下自动走零切会话快路径；同时通过盒内/盒外彩色 emoji 像素边缘校验、系统窗口真实 Unicode 标题提取与同一前景租约内二段 `Cmd+F` 词干回退，全面解决带首尾 emoji 群名的跨视图 OCR 漂移并严格保护编号相邻分群。',
    },
    install: 'pip install -U wechat-mcp-server',
    groups: [
      {
        heading: {
          en: '`search_chat_history`: category tabs, `Select send date` calendar jump, and zero-switch fast path',
          zh: '`search_chat_history`：分类标签页、原生 `Select send date` 日历跳转与零切会话快路径',
        },
        items: [
          {
            en: 'Drives WeChat 4.2’s per-chat `Search Chat History` (`UniqueChatSearchMsgWindow`) in background window-routed mode across `files` (`filename`, `sender`, `file_size`, `size_bytes`), `links` / `music` / `mini_programs` / `channels` (`title`, `source`, `sender` with `|`/`｜`/`丨` pipe splitting and `#07C160` highlighted title merging), and `media` thumbnail grids (`time_bucket`, `bucket_date_range`, `media_kind`, video `duration`, plus `"Search for Text in Images"`), while keeping `category="all"` keyword searches on the unread-safe `SearchMsgWindow` fast path.',
            zh: '在后台窗口定向模式下驱动单会话「查找聊天内容」（`UniqueChatSearchMsgWindow`），解析 `files`（文件名、发送者、大小与字节数）、`links` / `music` / `mini_programs` / `channels`（标题、来源与发送者，兼容 `|`/`｜`/`丨` 分隔及 `#07C160` 绿色高亮长标题拼接）与 `media` 缩略图网格（时间分桶、起止日期、图片/视频与 `mm:ss` 时长，及图片内文字检索），并在 `category="all"` 非空关键词时自动复用不消未读红点的全局 `SearchMsgWindow` 快路径。',
          },
          {
            en: 'Implements native `Select send date` calendar navigation (`Year` / `Month` combo-box dropdowns + calibrated 6×7 day grid) for empty-query `date_from` / `date_to` browsing, short-circuiting in O(1) when a month range has zero active days and scanning forward chronologically (`oldest_first`) across `YYYY-MM-DD` banners.',
            zh: '实现原生「按日期查找」日历面板导航（年份/月份下拉菜单与 6×7 网格自校准），支持无关键词 `date_from` / `date_to` 单日及跨月区间检索：区间无活跃日时 O(1) 即刻返回空结果，命中后沿 `YYYY-MM-DD` 日期横幅按 `oldest_first` 正序采集至 `date_to`。',
          },
        ],
      },
      {
        heading: {
          en: 'Emoji-bearing chat title pixel-edge verification and two-stage `Cmd+F` fallback',
          zh: '带首尾 emoji 会话名像素边缘校验与二段 `Cmd+F` 词干回退',
        },
        items: [
          {
            en: 'Separates `in_box` Vision emoji lookalikes (`®`, `③`, `⑤`, `3 `, ` 3`, ` 。Y`) from `outside_box` dropped emojis while excluding `#07C160` highlight green, unifying 4-tier matching (`P1` -> `P4`), active-chat reuse, `get_chat_info` drawer `group_name` cleanup, `SessionPickerWindow` recipient matching, true Unicode `kCGWindowName` extraction, and `ambiguous_chat_match` sibling-collision protection.',
            zh: '精确区分盒内彩色 emoji 替代字符（`®`、`③`、`⑤`、`3 `、` 3`、` 。Y`）与盒外丢字像素并排除 `#07C160` 搜索高亮绿，统一全部工具的四级匹配优先级、已开会话复用、`get_chat_info` 抽屉群名净化、转发选人匹配、系统窗口真实 Unicode 群名提取及重名兄弟群 `ambiguous_chat_match` 防串群保护。',
          },
        ],
      },
    ],
  },
  {
    version: '2026.12.25',
    date: '2026-12-25',
    title: {
      en: 'Progress notifications, cooperative cancellation, and official MCP Tasks extension (SEP-2663)',
      zh: '长耗时扫描进度保活通知、协作取消即刻释锁与官方 MCP Tasks 扩展（SEP-2663）',
    },
    summary: {
      en: 'Streams request-scoped `notifications/progress` updates across multi-scroll Vision scans and GUI lock queues so idle-timeout MCP clients (such as `pi`) never drop multi-minute history pages. Adds `ContextVar`-bound cooperative cancellation (`OperationCancelledError(BaseException)`) that aborts cancelled waiters before touching WeChat UI, halts in-flight scans at the next frame boundary, shields `finally:` window restoration, preserves committed `_PAGINATION_CACHE` prefixes, and releases `_WECHAT_GUI_LOCK` immediately. Implements the official `2026-07-28` MCP Tasks extension (`io.modelcontextprotocol/tasks`, SEP-2663) with grace-window automatic task promotion (`WECHAT_MCP_TASK_GRACE_SECONDS`).',
      zh: '在多屏 Vision 滚动扫描与 GUI 锁排队期间实时推送请求作用域 `notifications/progress` 通知，使 `pi` 等带空闲超时的客户端在数分钟深层分页中持续重置计时器而不丢结果；新增基于 `ContextVar` 的跨线程协作取消机制（`OperationCancelledError(BaseException)`），支持排队取消零 UI 触碰退出、扫描中途下一帧即停、`uninterruptible_cleanup()` 无中断窗口复位、已提交 `_PAGINATION_CACHE` 干净前缀保留与 `_WECHAT_GUI_LOCK` 立即释放；并在 `2026-07-28` 协议上完整实现官方 MCP Tasks 扩展（`io.modelcontextprotocol/tasks`，SEP-2663）及短宽限期自动任务晋升（`WECHAT_MCP_TASK_GRACE_SECONDS`）。',
    },
    install: 'pip install -U wechat-mcp-server',
    groups: [
      {
        heading: {
          en: 'Request-scoped `notifications/progress` across deep scans and GUI lock queues',
          zh: '深层分页与锁排队阶段的 `notifications/progress` 实时进度推送',
        },
        items: [
          {
            en: 'Emits monotonic, coalesced `notifications/progress` updates via non-blocking `call_soon_threadsafe` wakeups whenever `_meta.progressToken` is supplied across `fetch_messages_by_chat` (including fast-seek and forwarded `Chat History` popup scrolling), `search_chat_messages`, `read_moments`, `list_recent_chats`, `read_chat_link`, `download_chat_media`, and `_WECHAT_GUI_LOCK` wait heartbeats.',
            zh: '当客户端传入 `_meta.progressToken` 时，通过非阻塞 `call_soon_threadsafe` 单槽合并泵在 `fetch_messages_by_chat`（含缓存快进与合并转发弹窗滚动）、`search_chat_messages`、`read_moments`、`list_recent_chats`、`read_chat_link`、`download_chat_media` 及 `_WECHAT_GUI_LOCK` 排队等待心跳中推送严格单调递增的 `notifications/progress`。',
          },
        ],
      },
      {
        heading: {
          en: 'Cooperative cancellation, shielded UI cleanup, and partial pagination checkpoints',
          zh: '跨线程协作取消、无中断窗口清理与部分分页检查点保留',
        },
        items: [
          {
            en: 'Bridges `notifications/cancelled`, Streamable HTTP disconnects, and `tasks/cancel` into synchronous worker threads via `OperationMonitor`, aborting queued waiters within `<=100ms` without touching WeChat UI, halting active scans at the next frame boundary, wrapping `finally:` restoration (`_scroll_down_until_bottom`, closing owned auxiliary windows, restoring `SLPS` focus) in `uninterruptible_cleanup()`, and saving committed unmutated frame prefixes to `_PAGINATION_CACHE` for instant fast-seek retries.',
            zh: '通过 `OperationMonitor` 将 `notifications/cancelled`、Streamable HTTP 断连与 `tasks/cancel` 传入同步工作线程：排队阶段 `<=100ms` 即刻放弃且不触碰 UI，扫描阶段在下一帧边界立刻停止，在 `uninterruptible_cleanup()` 保护下完整执行回滚到底部、关闭辅助窗口及恢复 `SLPS` 焦点，并将已完整提交的干净帧前缀写入 `_PAGINATION_CACHE` 供紧随其后的重试快进续扫。',
          },
        ],
      },
      {
        heading: {
          en: 'Official MCP Tasks extension (`io.modelcontextprotocol/tasks`, SEP-2663)',
          zh: '官方 MCP Tasks 异步任务扩展（`io.modelcontextprotocol/tasks`，SEP-2663）',
        },
        items: [
          {
            en: 'Advertises `io.modelcontextprotocol/tasks` on `2026-07-28` and serves `tasks/get`, `tasks/cancel`, and `tasks/update` with grace-window automatic promotion (`WECHAT_MCP_TASK_GRACE_SECONDS`, default `5.0s`, `0` for immediate handles), live `statusMessage` tracking, bounded TTL retention (`WECHAT_MCP_TASK_TTL_MS`), `-32021` capability enforcement (including `subscriptions/listen` `taskIds`), and Streamable HTTP `Mcp-Name` routing header validation.',
            zh: '在 `2026-07-28` 协议上声明 `io.modelcontextprotocol/tasks` 并提供 `tasks/get`、`tasks/cancel`、`tasks/update`：默认以 `5.0s` 短宽限期（`WECHAT_MCP_TASK_GRACE_SECONDS`，设 `0` 立即转异步句柄）区分内联快返回与后台长任务晋升，实时同步 `statusMessage` 进度文本，并完整覆盖 TTL 保活（`WECHAT_MCP_TASK_TTL_MS`）、`-32021` 能力校验与 Streamable HTTP `Mcp-Name` 路由头校验。',
          },
        ],
      },
    ],
  },
  {
    version: '2026.12.24.2',
    date: '2026-12-24',
    title: {
      en: 'Vision sub-crop SIGBUS fix, long-group search hardening, and chat message timestamps with cached pagination',
      zh: 'Vision 子图裁剪 SIGBUS 崩溃修复、长群名搜索加固与会话消息时间戳及分页缓存加速',
    },
    summary: {
      en: 'Materializes strided `CGImageCreateWithImageInRect` sub-crops into contiguous `sub_w * 4` bitmap buffers so `VNImageRequestHandler` / `CIImage` never crashes with `SIGBUS` on page-aligned `screencapture -l` windows. Hardens `search_chat_messages` and chat navigation for WeChat 4.2 `Internet search results` ordering, single-character queries, and `240pt`-elided long group names, while adding sparse canvas `time` attribution and header/bottom-verified `_PAGINATION_CACHE` fast-resume to `fetch_messages_by_chat`.',
      zh: '将带父图跨距的 `CGImageCreateWithImageInRect` 子图紧致物化为独立 `sub_w * 4` 位图缓冲，彻底消除页对齐 `screencapture -l` 窗口在 `VNImageRequestHandler` / `CIImage` 中触发的 `SIGBUS` 越界崩溃；加固 `search_chat_messages` 与会话切换对 WeChat 4.2 `Internet search results` 分区顺序、高频单字查询及 `240pt` 省略截断长群名的解析与复用，并为 `fetch_messages_by_chat` 新增画布时间戳稀疏 `time` 字段与标题/底部双重签名校验的分页续扫缓存。',
    },
    install: 'pip install -U wechat-mcp-server',
    groups: [
      {
        heading: {
          en: 'Tightly-packed Vision OCR sub-crop materialization',
          zh: 'Vision OCR 子图紧致物化防页边界越界崩溃',
        },
        items: [
          {
            en: 'Adds `materialize_cgimage` (with `ExtendedSRGB` HDR fallback to `DeviceRGB`) and `crop_cgimage` across `wechat_vision.py`, `list_recent_chats_utils.py`, and `forwarded_messages_utils.py`, preventing `-[CIImage initWithCGImage:options:]` from reading `x * 4` bytes past the final scanline into unmapped VM pages when cropping `x > 0` regions such as `SearchMsgWindow`’s right detail pane.',
            zh: '在 `wechat_vision.py`、`list_recent_chats_utils.py` 与 `forwarded_messages_utils.py` 中新增 `materialize_cgimage`（支持 `ExtendedSRGB` 扩展色域回退 `DeviceRGB`）与 `crop_cgimage`，消除 `x > 0` 右侧子图（如 `SearchMsgWindow` 详情栏）在 `-[CIImage initWithCGImage:options:]` 中按父图 `bytesPerRow` 越过末行读取未映射内存页导致的 `SIGBUS` 崩溃。',
          },
        ],
      },
      {
        heading: {
          en: 'High-frequency search queries and narrow-column elided group names',
          zh: '高频单字搜索与窄栏省略截断长群名识别复用',
        },
        items: [
          {
            en: 'Scrolls past WeChat 4.2’s `Internet search results` section in `Cmd+F` instead of stopping early, prioritizes `View All(...)` and `>=2`-hit rows so 1-hit snippets never jump the main window instead of opening `SearchMsgWindow`, cleans fused ellipsis + timestamp + scrollbar artifacts (`<group>...13:24`, `8188 related message(s) in ...`) in `SearchMsgWindow`’s `240pt` left pane, and matches full group names against unique elided rows (raising `ambiguous_chat_match` when sibling groups collide).',
            zh: '在 `Cmd+F` 中正常越过位于聊天记录上方的 `Internet search results` 分区，优先点击 `View All(...)` 与多命中行以避免单命中摘要行误跳主窗口而不弹 `SearchMsgWindow`；清洗 `SearchMsgWindow` 左侧 `240pt` 窄栏省略标题粘连时间戳/滚动条噪声与空格截断计数行，支持完整长群名与唯一左栏省略行匹配（多条同前缀兄弟群碰撞时显式报 `ambiguous_chat_match`）。',
          },
          {
            en: 'Reuses the active chat without re-clicking the sidebar when `list_recent_chats` returns an elided sidebar title (`"<prefix>…"`) while the wide `chat_header` displays the full group name, strips trailing `…` automatically before typing into `Cmd+F`, and avoids speculative clicks on unread elided rows.',
            zh: '当 `list_recent_chats` 返回窄侧栏省略群名（`"<前缀>…"`）而宽标题栏显示完整群名时，`is_same_chat_name` 直接判定为同一活动会话不再重复重点击；转入 `Cmd+F` 搜索前自动剥离末尾省略号，并对未读省略行跳过推测点击以保护未读红点。',
          },
        ],
      },
      {
        heading: {
          en: 'Chat canvas timestamps and cached sequential `offset` pagination',
          zh: '会话画布时间戳提取与顺序 `offset` 分页续扫加速',
        },
        items: [
          {
            en: '`fetch_messages_by_chat` now extracts centered WeChat canvas timestamp dividers (such as `"Yesterday 19:42"`, `"昨天 23:54"`, `"12/10 21:45"`, `"14:20"`) and propagates them chronologically as a sparse `"time": str` field on returned messages.',
            zh: '`fetch_messages_by_chat` 现可提取聊天画布居中的时间戳分隔条（如 `"Yesterday 19:42"`、`"昨天 23:54"`、`"12/10 21:45"`、`"14:20"`）并按时间顺序前向填充为消息的稀疏 `"time": str` 字段。',
          },
          {
            en: 'Adds a header-and-bottom-verified `_PAGINATION_CACHE` fast-seek checkpoint (tracking `english_refined_rev`, `forwarded_done_rev`, and `voice_done_rev`) plus single-pass OCR on skipped frames, accelerating sequential `offset` pagination across 60–120+ messages by ~3–8× while auto-invalidating on incoming messages or sent replies/forwards.',
            zh: '新增标题栏与底部画面双重签名校验的 `_PAGINATION_CACHE` 快速定位续扫缓存（精确追踪 `english_refined_rev`、`forwarded_done_rev` 与 `voice_done_rev`）及已跳过帧单遍 OCR，使 60–120+ 条历史消息的顺序 `offset` 分页提速约 3–8 倍，并在新消息到达或发送/转发后自动失效。',
          },
        ],
      },
    ],
  },
  {
    version: '2026.12.24.1',
    date: '2026-12-24',
    title: {
      en: 'macOS 27.2 screencapture auto-fallback and contact Moments album stability fixes',
      zh: 'macOS 27.2 窗口截图自动回退与好友朋友圈相册稳定性修复',
    },
    summary: {
      en: 'Probes `CGWindowListCreateImage` with a `1.5s` watchdog and stickily fails over to `/usr/sbin/screencapture -x -o -l` (`WECHAT_MCP_CAPTURE_BACKEND`) when macOS 15+/27.2 blocks or hangs the obsoleted CoreGraphics bridge in unbundled daemon hosts. Fixes duplicate posts, false `author_is_emoji` flags on CJK remarks, horizontal multi-tile `Pin` merging, and consecutive-call `moments_open_failed` edge cases in `read_moments(scope="contact")`.',
      zh: '为 `capture_window` 增加首次 `1.5s` 守护线程探测并在 macOS 15+/27.2 无 `.app` RunLoop 守护进程宿主触发 `CGWindowListCreateImage` 30 秒挂起或返回 `nil` 时粘性切换至 `/usr/sbin/screencapture -x -o -l`（`WECHAT_MCP_CAPTURE_BACKEND`）；修复 `read_moments(scope="contact")` 在详情补齐下的重复返回、中文备注误标 `author_is_emoji`、横向多格置顶合并及连续调用偶发 `moments_open_failed` 问题。',
    },
    install: 'pip install -U wechat-mcp-server',
    groups: [
      {
        heading: {
          en: 'Window capture watchdog and `screencapture -l` fallback',
          zh: '窗口截图超时守护与 `screencapture -l` 粘性回退',
        },
        items: [
          {
            en: '`capture_window` now probes `Quartz.CGWindowListCreateImage` with a `1.5s` watchdog on first use (`WECHAT_MCP_CAPTURE_BACKEND=auto`, or explicit `cgwindow` / `screencapture`). When CoreGraphics’s obsoleted ScreenCaptureKit bridge times out (~30s) or returns `None` on a live sharable window (`kCGWindowSharingState != 0`), the server switches stickily to `/usr/sbin/screencapture -x -o -l <window_id> -t png`, decoding into an in-memory `CGImage` while keeping `window_sharing_disabled` diagnostics intact.',
            zh: '`capture_window` 在默认 `WECHAT_MCP_CAPTURE_BACKEND=auto`（亦支持显式 `cgwindow` / `screencapture`）下首次调用以 `1.5s` 超时守护探测 `Quartz.CGWindowListCreateImage`；若在 macOS 27.2 后台宿主环境中遇到 CoreGraphics 旧桥接超时或对 `kCGWindowSharingState != 0` 的窗口返回 `None`，立即粘性切换至 `/usr/sbin/screencapture -x -o -l <window_id> -t png` 并读入内存 `CGImage`，同时完整保留 `window_sharing_disabled` 诊断。',
          },
        ],
      },
      {
        heading: {
          en: 'Contact Moments album deduplication, multi-tile pins and session recovery',
          zh: '好友朋友圈相册去重、多格置顶切分与连续会话恢复',
        },
        items: [
          {
            en: 'Preserves Level-1 album row geometry and date labels alongside `Details`-enriched items, adds post-`Details` identity deduplication, excludes right-edge macOS overlay scrollbars from stationary boundary checks (`shift_dy == 0`), and keys horizontal `Pin` row deduplication by `pin_index` plus `1px`/valley multi-tile splitting so side-by-side pinned posts are neither duplicated nor merged.',
            zh: '在 `_SeenPostTrack` 中同时保留一级相册行几何/日期与 `Details` 富化结果并增加出详情后的二次身份去重；滚动检测区排除右侧悬浮滚动条并在 `shift_dy == 0` 触底时保持追踪坐标静止；横向多格「置顶」支持 `1px` 步进谷值切分并按 `pin_index` 区分槽位，避免重复返回或合并丢失。',
          },
          {
            en: 'Clears false `author_is_emoji` flags when `Details` falls back to a contact’s remark name (and guards short emoji-author `Details` posts against steel-blue location or likes lines), routes profile-card clicks passively to `host_wid`, adds foreground retry plus chat-drawer fallback on Contacts-tab `moments_open_failed`, and restores `SLPS` key focus to `main_wid` on session close.',
            zh: '修复 `Details` 回退联系人中文备注时残留 `author_is_emoji=True` 的问题（并防止短动态把钢蓝色定位行或点赞行误判为作者名）；资料卡点击统一被动定向至 `host_wid`，为后台通讯录打开相册增加短暂前台重试与会话抽屉自动回退，并在会话关闭时调用 `ensure_slps_key_window` 将内部焦点归还主窗口。',
          },
        ],
      },
    ],
  },
  {
    version: '2026.12.24',
    date: '2026-12-24',
    title: {
      en: 'Moments timeline and user album reading, dry-run-gated liking and commenting',
      zh: '朋友圈时间线与指定用户相册浏览、预检驱动的点赞与评论回复',
    },
    summary: {
      en: 'Grows the server to fourteen tools with `read_moments` and `interact_moment`. Paginates the global Moments timeline, any 1-on-1 contact’s personal Moments album (without clearing unread chat badges), or your own Moments album with `Pin` deduplication, privacy visibility notices, likes and comment threads; previews and executes likes, unlikes, comments and comment replies behind `confirm=False` with a 4-layer self-comment delete guard.',
      zh: '新增 `read_moments` 与 `interact_moment`，工具总数扩展至 14 个：支持分页浏览朋友圈全局时间线、指定单聊好友的个人朋友圈相册（不消除聊天列表未读角标）与本人朋友圈相册，自动完成置顶卡片去重、可见范围提示识别、点赞与评论回复线程提取；支持默认 `confirm=False` 预检的点赞、取消点赞、评论与回复评论，并内置 4 层本人评论防误删保护。',
    },
    install: 'pip install -U wechat-mcp-server',
    groups: [
      {
        heading: {
          en: 'Moments timeline and personal album reading',
          zh: '朋友圈时间线与个人相册分页读取',
        },
        items: [
          {
            en: 'New `read_moments(chat_name=None, scope=None, limit=10, offset=0, include_interactions=True)`: reads Moments posts newest-first across `scope="timeline"` (global `"Moments"` window), `scope="contact"` (a 1-on-1 friend’s Moments album via Contacts directory profile lookup so unread badges in Chats stay intact), and `scope="self"`, rejecting groups and built-in accounts upfront with `chat_type_mismatch`.',
            zh: '新增 `read_moments(chat_name=None, scope=None, limit=10, offset=0, include_interactions=True)`：支持按从新到旧分页读取 `scope="timeline"`（全局朋友圈窗口）、`scope="contact"`（单聊好友个人相册，优先经通讯录名片进入以保留聊天列表未读角标）与 `scope="self"`（本人相册），对群聊与内置账号直接返回 `chat_type_mismatch`。',
          },
          {
            en: 'Filters `Sponsored` / `广告` ad cards, expands `Show More` / `全文` collapsed captions in place, detects color-emoji author names (`author_is_emoji=True`) and `self_nickname`, surfaces album privacy banners (`visibility_notice`, such as `"Only 3 days of Moments are visible"`), deduplicates `Pin` / `置顶` tiles against chronological rows (including textless photo/video `Pin` tiles via thumbnail visual signatures), and drills through both direct `Details` views and two-stage `"Pinned Posts"` sub-lists when `include_interactions=True` to collect full captions, exact timestamps, `likes` and two-line timestamped comments.',
            zh: '自动过滤「广告」卡片、原地展开「全文」折叠长文、识别含彩色 Emoji 作者昵称（`author_is_emoji=True`）与本人昵称 `self_nickname`、提取相册可见范围提示（`visibility_notice`，如「仅展示最近三天的朋友圈」）、通过正文与缩略图视觉签名将「置顶」卡片与时间轴条目去重合并，并在 `include_interactions=True` 时支持直接进入「详情」或经二级置顶列表页进入「详情」提取完整正文、精确时间、点赞列表与双行时间戳评论。',
          },
          {
            en: 'Adds zero-gap overlapping horizontal `ocr_region_banded` slicing in `wechat_vision.py` for dense tall portrait Moments feeds and extends `find_main_wechat_window` with `exclude_window_ids` so standalone `WeChat (Window)` album windows are never mistaken for the main chat window.',
            zh: '在 `wechat_vision.py` 中新增零盲区重叠水平分带 `ocr_region_banded` 以提升高竖屏朋友圈流的小字号识别率，并为 `find_main_wechat_window` 增加 `exclude_window_ids` 参数，防止独立 `WeChat (Window)` 相册窗口被误判为主聊天窗口。',
          },
        ],
      },
      {
        heading: {
          en: 'Dry-run-gated Moments liking, commenting and self-delete protection',
          zh: '预检驱动的朋友圈点赞、评论回复与本人评论防误删',
        },
        items: [
          {
            en: 'New `interact_moment(action, chat_name=None, scope=None, query=None, author=None, occurrence=1, comment_text=None, reply_to_author=None, reply_to_query=None, comment_index=None, comment_occurrence=1, confirm=False)`: previews (`confirm=False`) or executes (`confirm=True`) `"like"`, `"unlike"`, `"comment"` and `"reply_comment"`, using passive `layer=3` `••` action-pill routing so `hidesOnDeactivate` popovers are not dismissed before click delivery and checking live `Like` / `Cancel` labels for idempotent `already_liked` / `not_liked` results.',
            zh: '新增 `interact_moment(action, chat_name=None, scope=None, query=None, author=None, occurrence=1, comment_text=None, reply_to_author=None, reply_to_query=None, comment_index=None, comment_occurrence=1, confirm=False)`：支持对 `"like"`、`"unlike"`、`"comment"` 与 `"reply_comment"` 先做 `confirm=False` 零副作用预检再以 `confirm=True` 执行；采用被动 `layer=3` `••` 胶囊点击避免 `hidesOnDeactivate` 浮层失焦收起，并根据实时 `Like` / `Cancel` 状态保证点赞与取消点赞的幂等性。',
          },
          {
            en: 'Prevents accidental comment deletion when clicking your own comment in WeChat Moments via a 4-layer guard: zero-click `self_nickname` check (`cannot_reply_to_self_comment`), post-click inline composer verification, inline `Delete` / `删除` pill detection with `Escape` abort, and pre-submit confirmation-modal abort.',
            zh: '针对微信朋友圈点击本人评论会弹出删除提示的机制内置 4 层防误删保护：`self_nickname` 零点击自检（`cannot_reply_to_self_comment`）、点击后内联输入框出现校验、原地 `Delete`/`删除` 胶囊检测与 `Escape` 取消，以及提交前确认弹窗拦截。',
          },
        ],
      },
    ],
  },
  {
    version: '2026.12.23',
    date: '2026-12-23',
    title: {
      en: 'Rich link reading, forwarded media downloading and unified background delivery',
      zh: '图文链接提取、合并转发图片/文件另存与统一后台定向投递',
    },
    summary: {
      en: 'Adds a twelfth tool, `read_chat_link`, to extract full `http(s)` URLs and rendered article text from rich `[Link]` cards in chats and forwarded bundles. Classifies actionable sub-items inside `fetch_messages_by_chat(expand_forwarded=True)`, extends `download_chat_media` to save photos and files from forwarded `Chat History` / `Group Chat History` bundles (`depth <= 2`), unifies intent-driven background window-routed delivery without mode flags, and matches Vision OCR lookalikes on color-emoji chat titles.',
      zh: '新增第十二个工具 `read_chat_link`，提取主会话与合并转发中图文 `[Link]` 卡片的完整 `http(s)` URL 与渲染正文；在 `fetch_messages_by_chat(expand_forwarded=True)` 中为可操作转发子项稀疏标注类型与序号，扩展 `download_chat_media` 支持另存合并转发（最多 2 层）中的图片与文件；将按意图驱动的后台窗口定向输入统一为唯一默认架构，并支持含彩色 Emoji 会话标题的 Vision OCR 近似匹配。',
    },
    install: 'pip install -U wechat-mcp-server',
    groups: [
      {
        heading: {
          en: 'Rich link extraction and forwarded bundle media downloading',
          zh: '图文链接提取与合并转发媒体/文件另存',
        },
        items: [
          {
            en: 'New `read_chat_link(chat_name=None, query=None, sender=None, occurrence=1, forwarded_query=None, forwarded_occurrence=None, sub_index=None, include_content=True, max_scrolls=2)`: opens a rich `[Link]` share card in WeChat’s built-in browser (`WeChat (Window)`), copies the exact `http(s)` URL via the top-bar `(...)` → `Copy Link` menu while fencing off the right split-view dock controls and restoring `NSPasteboard`, optionally rewinds and scrolls up to `max_scrolls` (`0..10`) additional viewports of rendered article body (cropping Official Account sticky footers and deduplicating overlap), and closes all owned browser/popup windows in LIFO order.',
            zh: '新增 `read_chat_link(chat_name=None, query=None, sender=None, occurrence=1, forwarded_query=None, forwarded_occurrence=None, sub_index=None, include_content=True, max_scrolls=2)`：在微信内置浏览器（`WeChat (Window)`）中打开图文 `[Link]` 分享卡片，避开右侧分屏停靠按钮区通过顶栏 `(...)` →「复制链接」提取精确 `http(s)` URL 并无损恢复剪贴板，可选回顶并滚动提取最多 `max_scrolls`（`0..10`）屏渲染正文（裁剪公众号底栏并自动去重拼接），结束后按 LIFO 顺序关闭所有新建窗口。',
          },
          {
            en: '`fetch_messages_by_chat(expand_forwarded=True)` now detects `"Group Chat History"` popups as well as `"Chat History"` and sparsely annotates actionable sub-items inside `forwarded_messages` with `1`-based `index` and `kind` (`"file" | "link" | "image" | "forwarded"`, plus `file_name` / `file_size` / `file_status`, `link_title` / `link_source`, or `forwarded_title`), while plain-text sub-messages keep `{"sender", "time", "text"}`.',
            zh: '`fetch_messages_by_chat(expand_forwarded=True)` 新增支持 `"Group Chat History"` 弹窗识别，并为 `forwarded_messages` 中的可操作子项稀疏标注 1 起始 `index` 与 `kind`（`"file" | "link" | "image" | "forwarded"`，附带 `file_name` / `file_size` / `file_status`、`link_title` / `link_source` 或 `forwarded_title`），纯文本子项保持 `{"sender", "time", "text"}` 不变。',
          },
          {
            en: '`download_chat_media(..., forwarded_query=None, forwarded_occurrence=None, sub_index=None, max_size_mb=100.0)` saves photos, screenshots and file cards from inside forwarded `Chat History` / `Group Chat History` bundles (`depth <= 2`), triggers preview download and background progress polling for `Not Downloaded` files, blocks oversized undownloaded files zero-click with `file_too_large`, and drives `NSSavePanel` `GoToWindow` directly through Accessibility `PathTextField`.',
            zh: '`download_chat_media(..., forwarded_query=None, forwarded_occurrence=None, sub_index=None, max_size_mb=100.0)` 支持从合并转发（最多 2 层）中另存照片、截图与文件卡片，对 `Not Downloaded` 文件自动触发预览下载与后台进度轮询，对超限未下载文件零点击返回 `file_too_large`，并通过无障碍 `PathTextField` 直接驱动 `NSSavePanel` 路径跳转。',
          },
        ],
      },
      {
        heading: {
          en: 'Unified background window-routed delivery and emoji chat matching',
          zh: '统一后台窗口定向输入与 Emoji 会话名匹配',
        },
        items: [
          {
            en: 'Unifies background window-routed delivery (`CGEventPostToPid` + `CGEventSetWindowLocation` + intent-driven per-window `SLPS` key focus + SkyLight focus restoration after Carbon context menus and pinned layer-3 edit popovers) as the single default architecture across all 12 tools, removing the legacy `--delivery-mode` / `WECHAT_MCP_DELIVERY_MODE` toggle and running `SearchMsgWindow` history search, 1-on-1 contact profile cards, `add_contact_by_wechat_id` and Moments navigation in the background.',
            zh: '将后台窗口定向投递（`CGEventPostToPid` + `CGEventSetWindowLocation` + 按意图切换的单窗口 `SLPS` 焦点 + Carbon 右键菜单后 SkyLight 焦点恢复与 layer-3 编辑浮层锚定）统一为全部 12 个工具的默认架构，移除 `--delivery-mode` / `WECHAT_MCP_DELIVERY_MODE` 开关，并将 `SearchMsgWindow` 历史搜索、单聊资料卡、`add_contact_by_wechat_id` 与朋友圈导航纳入后台定向执行。',
          },
          {
            en: 'Adds `O(N)` memoized Vision-OCR lookalike matching for color-emoji chat names (such as `♿FinNLP@ACL♿`) across active-header reuse, sidebar lookup and `Cmd+F` search while rejecting unrequested ellipsis truncations, bracketed/hyphenated group suffixes and multi-character word or number substitutions.',
            zh: '新增面向含彩色 Emoji 会话名（如 `♿FinNLP@ACL♿`）的 `O(N)` 记忆化 Vision OCR 字形近似匹配，覆盖顶栏复用、侧栏查找与 `Cmd+F` 搜索，同时严格拦截省略号截断、括号/连字符群序号与多字符词或数字替换。',
          },
        ],
      },
    ],
  },
  {
    version: '2026.12.22',
    date: '2026-12-22',
    title: {
      en: 'Background window-routed delivery, unclipped capture and sharing diagnostics',
      zh: '后台窗口定向输入、无裁剪窗口截取与截屏屏蔽诊断',
    },
    summary: {
      en: 'Runs WeChat in the background by default without stealing focus or moving your cursor, using window-routed `CGEventPostToPid` clicks, pixel scrolls and clipboard-free UTF-16 Unicode typing (`--delivery-mode auto | background | foreground`). Fixes off-edge `CGWindow` clipping with `CGRectNull`, diagnoses WeChat’s `kCGWindowSharingState = 0` black-screen privacy toggle (`window_sharing_disabled`) and minimized/hidden/off-Space states, and switches releases to UTC date-based CalVer (`YYYY.M.D`).',
      zh: '默认在后台定向操作微信，不抢焦点、不挪动物理鼠标：通过 `CGEventPostToPid` 窗口定向点击、像素级滚轮与免剪贴板 UTF-16 Unicode 直输执行操作（`--delivery-mode auto | background | foreground`）。改用 `CGRectNull` 修复窗口贴边黑边裁切，精确识别微信 `kCGWindowSharingState = 0` 截屏隐私开关（`window_sharing_disabled`）及最小化/隐藏/跨桌面空间状态，并起用 UTC 日期版本号（CalVer `YYYY.M.D`）。',
    },
    install: 'pip install -U wechat-mcp-server',
    groups: [
      {
        heading: {
          en: 'Background window-routed input and delivery modes',
          zh: '后台窗口定向输入与投递模式',
        },
        items: [
          {
            en: 'New `--delivery-mode {auto,background,foreground}` flag and `WECHAT_MCP_DELIVERY_MODE` environment variable (default `auto`). Left/right clicks, long-presses, pixel scroll-wheel events and Unicode text typing are routed straight to the target WeChat `CGWindowID` (`CGEventSetWindowLocation` + per-window `SLPS` key focus + `CGEventPostToPid` + `CGEventKeyboardSetUnicodeString`), leaving the physical pointer and `NSPasteboard` untouched.',
            zh: '新增 `--delivery-mode {auto,background,foreground}` 参数与 `WECHAT_MCP_DELIVERY_MODE` 环境变量（默认 `auto`）。左键、右键、长按、像素级滚轮和 Unicode 文字直输直接定向发往目标微信 `CGWindowID`（`CGEventSetWindowLocation` + 单窗口 `SLPS` 焦点 + `CGEventPostToPid` + `CGEventKeyboardSetUnicodeString`），不移动物理光标，文字输入也不再占用剪贴板。',
          },
          {
            en: 'Multi-page `list_recent_chats` scrolling and top rewind, `fetch_messages_by_chat` (including voice transcription and forwarded `Chat History` popups), `reply_to_messages_by_chat`, group `get_chat_info` / `edit_group_chat_info`, image `download_chat_media`, `forward_message_by_chat`, and text-only `publish_moment` run in the background without activating WeChat. `open_chat_for_contact` scrolls the background sidebar before falling back to global search.',
            zh: '`list_recent_chats` 多页滚动与回顶、`fetch_messages_by_chat`（含语音转文字和合并转发弹窗）、`reply_to_messages_by_chat`、群聊 `get_chat_info` / `edit_group_chat_info`、图片 `download_chat_media`、`forward_message_by_chat` 以及纯文本 `publish_moment` 均在后台完成，不激活微信。`open_chat_for_contact` 会先在后台滚动侧栏查找会话，未命中再回退全局搜索。',
          },
          {
            en: 'Operations that macOS `WindowServer` hides while WeChat is inactive (`Cmd+F` `hidesOnDeactivate` global search popovers, 1-on-1 contact profile cards, and sandboxed Powerbox `NSOpenPanel` / `NSSavePanel` file sheets) acquire a brief foreground lease in `auto` mode and restore your previous frontmost app immediately afterwards, or refuse without stealing focus (`error_code="foreground_required"`) in `background` mode.',
            zh: '对于 macOS `WindowServer` 在非活跃时隐藏的浮层（`Cmd+F` 全局搜索下拉浮层、单聊联系人资料卡）和沙盒系统文件面板（`NSOpenPanel` / `NSSavePanel`），`auto` 模式会短暂借用焦点并在该步结束后立即切回原前台应用；`background` 模式绝不抢焦点，直接返回 `error_code="foreground_required"`。',
          },
        ],
      },
      {
        heading: {
          en: 'Unclipped `CGRectNull` capture and window-sharing diagnostics',
          zh: '`CGRectNull` 无裁剪窗口截取与窗口状态诊断',
        },
        items: [
          {
            en: '`capture_window` now passes `Quartz.CGRectNull` to `CGWindowListCreateImage`, reading the full unclipped 2x Retina backing buffer even when WeChat sits partially off-display under Show Desktop, Stage Manager, AeroSpace or multi-monitor setups.',
            zh: '`capture_window` 改为向 `CGWindowListCreateImage` 传入 `Quartz.CGRectNull`，即使微信在显示桌面、台前调度、AeroSpace 或多显示器边缘部分超出屏幕，也能读取完整的 2x Retina 窗口缓冲而不再出现黑边裁切。',
          },
          {
            en: 'Detects `kCGWindowSharingState == 0` (`NSWindowSharingNone`) up front and on blacked-out frames, returning `error_code="window_sharing_disabled"` with instructions to uncheck WeChat’s *"Hide current window when taking screenshot"* (`截图时隐藏当前窗口`) setting, and distinguishes `app_hidden`, `window_minimized` and `window_on_other_space` across all 11 tools.',
            zh: '显式检测 `kCGWindowSharingState == 0`（`NSWindowSharingNone`）及全黑屏蔽帧，直接返回 `error_code="window_sharing_disabled"` 并提示关闭微信「截图时隐藏当前窗口」设置；同时在全部 11 个工具中区分 `app_hidden`、`window_minimized` 与 `window_on_other_space`。',
          },
        ],
      },
    ],
  },
  {
    version: '0.4.0',
    date: '2026-12-14',
    title: {
      en: 'Images and files, voice transcription, history search, forwarding',
      zh: '图片与文件收发、语音转文字、聊天记录搜索、转发',
    },
    summary: {
      en: 'Grows the server from seven tools to eleven, so an agent can work with more than plain text. It downloads chat images and files, sends local ones, has WeChat transcribe voice notes without playing them, expands forwarded `Chat History` cards, triages unread chats and searches local history without clearing a badge, reads contact and group info, and forwards messages with a dry run by default.',
      zh: '工具从七个增加到十一个，Agent 能处理的不再只有纯文字：下载聊天里的图片和文件，发送本地文件和图片，让微信转写语音条而不播放声音，展开合并转发的「聊天记录」，分拣未读会话、搜索本地聊天记录时不消除任何红点，查看联系人与群聊资料，转发消息时默认先预检。',
    },
    install: 'pip install -U wechat-mcp-server',
    groups: [
      {
        heading: {
          en: 'Images, files, voice and forwarded chat history',
          zh: '图片、文件、语音与合并转发',
        },
        items: [
          {
            en: 'New `download_chat_media(chat_name=None, query=None, media_type="any", sender=None, occurrence=1, output_dir=None)`: saves an image bubble (photo, GIF or screenshot, including photos with no text and low-contrast screenshots located from the avatar) or a file card to a local path, without overwriting an existing file. It copies the original file through the clipboard as a security-scoped `NSURL`, falls back to `NSSavePanel`, and returns `saved_path`, `mime_type`, `size_bytes`, and `width`/`height` for images.',
            zh: '新增 `download_chat_media(chat_name=None, query=None, media_type="any", sender=None, occurrence=1, output_dir=None)`：把图片气泡（照片、GIF、截图，包括没有文字的照片和靠头像定位的低对比度截图）或文件卡片保存到本地路径，不覆盖已有文件。原文件以安全作用域 `NSURL` 的形式经剪贴板复制取出，失败时改用 `NSSavePanel`；返回 `saved_path`、`mime_type`、`size_bytes`，图片另带 `width`/`height`。',
          },
          {
            en: '`reply_to_messages_by_chat(..., file_paths=None)` sends `1..9` local files or images in order. Each one is pasted as an `NSURL` through `NSPasteboard`, which keeps the original filename, and the clipboard is restored afterwards. When the input box already holds an unsent draft the call stops with `composer_has_draft`. The paths that were sent come back in `sent_files`.',
            zh: '`reply_to_messages_by_chat(..., file_paths=None)` 按顺序发送 `1..9` 个本地文件或图片：每个文件以 `NSURL` 形式经 `NSPasteboard` 粘贴，保留原文件名，之后恢复剪贴板。输入框里已有未发出的草稿时，返回 `composer_has_draft` 并停止。已发出的路径放在 `sent_files` 里返回。',
          },
          {
            en: '`fetch_messages_by_chat(..., transcribe_voice=True)` finds `1"` to `60"` voice bars from either side and reads, or triggers, WeChat’s own `Audio to Text` / `语音转文字` transcript without playing audio. The transcript is returned in `text` with `is_voice=True`, `voice_transcribed` and `voice_duration_sec`, and can be quoted with `quote_message`. Pass `transcribe_voice=False` to leave the unread red dot on voice bars.',
            zh: '`fetch_messages_by_chat(..., transcribe_voice=True)` 识别双方 `1"` 到 `60"` 的语音条，读取或触发微信自带的「语音转文字」，不播放声音。转写结果放在 `text` 里，并带 `is_voice=True`、`voice_transcribed`、`voice_duration_sec`，可以用 `quote_message` 引用。传 `transcribe_voice=False` 可保留语音条上的未读红点。',
          },
          {
            en: '`fetch_messages_by_chat(..., expand_forwarded=True)` opens each forwarded `Chat History` / `聊天记录` card inside the requested `[offset, offset + limit)` page, reads its messages in order into `forwarded_messages` (`[{"sender", "time", "text"}]`) and closes the viewer. A card still counts as one top-level message for `limit` and `offset`.',
            zh: '`fetch_messages_by_chat(..., expand_forwarded=True)` 打开当前 `[offset, offset + limit)` 分页内每张合并转发的「聊天记录」卡片，按顺序把其中的消息读进 `forwarded_messages`（`[{"sender", "time", "text"}]`），然后关闭查看窗口。每张卡片在 `limit` 和 `offset` 里仍只算一条顶层消息。',
          },
        ],
      },
      {
        heading: {
          en: 'Unread triage, local search and chat info',
          zh: '未读分拣、本地搜索与会话资料',
        },
        items: [
          {
            en: '`list_recent_chats(limit=None, unread_only=False)` gains `limit` and `unread_only` and reads the inbox without clicking: numeric unread badges and the red dots on muted chats (`unread_badge`, `unread_count`), `[Someone@me]` (`mentioned_me`), `[Draft]` (`has_draft`), timestamps and previews. When rows below the visible ones are needed, it scrolls the sidebar down and then back to the top.',
            zh: '`list_recent_chats(limit=None, unread_only=False)` 新增 `limit` 和 `unread_only` 两个参数，不点击就能读收件箱：数字未读角标和免打扰会话的红点（`unread_badge`、`unread_count`）、`[有人@我]`（`mentioned_me`）、`[草稿]`（`has_draft`）、时间和消息预览。需要可见范围以下的会话时，向下滚动侧栏，结束后滚回顶部。',
          },
          {
            en: 'New read-only `search_chat_messages(query, chat_name=None, limit=20, offset=0, max_chats=5)`: drives WeChat’s separate `Search chat history` window (`SearchMsgWindow`) and returns matches `newest_first`. A global search splits `limit` across up to `max_chats` chats, and a single-chat search pages with `offset`. Keywords that WeChat highlights in green (`#07C160`) stay in the returned text. The main window stays on its chat and no unread badge is cleared.',
            zh: '新增只读 `search_chat_messages(query, chat_name=None, limit=20, offset=0, max_chats=5)`：操作微信独立的「搜索聊天记录」窗口（`SearchMsgWindow`），结果按 `newest_first` 返回。全局搜索把 `limit` 分给最多 `max_chats` 个会话，单会话搜索用 `offset` 翻页。被微信标成绿色（`#07C160`）的关键词保留在返回的文字里。主窗口停在原来的会话上，不消除任何未读角标。',
          },
          {
            en: 'New read-only `get_chat_info(chat_name=None)`: for a group it returns `member_count`, `group_name`, a `group_notice` preview, `group_remark`, `my_alias_in_group` and the visible `members`; for a 1-on-1 contact, `wechat_id`, `nickname`, `remark`, `description`, `tags`, `region` and `source`; for both, `mute_notifications` and `pin_to_top`.',
            zh: '新增只读 `get_chat_info(chat_name=None)`：群聊返回 `member_count`、`group_name`、`group_notice` 预览、`group_remark`、`my_alias_in_group` 和可见的 `members`；单聊联系人返回 `wechat_id`、`nickname`、`remark`、`description`、`tags`、`region`、`source`；两者都带 `mute_notifications` 和 `pin_to_top`。',
          },
          {
            en: 'In a group where WeChat shows member names, `"OTHER"` bubbles from `fetch_messages_by_chat` and the `quoted` field of `reply_to_messages_by_chat` carry `sender_name`.',
            zh: '群聊里微信显示成员昵称时，`fetch_messages_by_chat` 返回的 `"OTHER"` 气泡和 `reply_to_messages_by_chat` 的 `quoted` 字段带 `sender_name`。',
          },
        ],
      },
      {
        heading: {
          en: 'Forwarding with a dry run',
          zh: '先预检的转发',
        },
        items: [
          {
            en: 'New `forward_message_by_chat(to_chat_name, from_chat_name=None, query=None, message_type="any", sender=None, occurrence=1, leave_message=None, confirm_forward=False)`: forwards a text bubble, photo or screenshot, video, file card, link card or forwarded `Chat History` card to `1..9` contacts or groups through `SessionPickerWindow`. With the default `confirm_forward=False` it selects and verifies every recipient in the picker, clicks `Cancel` and sends nothing; call it again with `confirm_forward=True` once the user has confirmed. Recipients are matched by exact name only: an ambiguous match stops the call, and a recipient that is already selected is not clicked a second time.',
            zh: '新增 `forward_message_by_chat(to_chat_name, from_chat_name=None, query=None, message_type="any", sender=None, occurrence=1, leave_message=None, confirm_forward=False)`：通过 `SessionPickerWindow` 把文字气泡、照片或截图、视频、文件卡片、链接卡片或合并转发的「聊天记录」卡片转发给 `1..9` 个联系人或群聊。默认 `confirm_forward=False`：在弹窗里勾选并核对每个接收方，点「取消」，什么都不发出；用户确认后再以 `confirm_forward=True` 调用。接收方只按完整名称匹配：有多个同名候选时停止，已经勾选的接收方不会被再点一次。',
          },
        ],
      },
    ],
  },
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
    install: 'pip install wechat-mcp-server==0.3.1',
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
            en: 'Dividers and target geometry adapt across arbitrary `sidebar_list`, `message_area` and `composer_area` splitter combinations. This covers `76pt` avatar-only and `123pt` elided narrow sidebars up to wide sidebars, `97pt` short message viewports and tall composers, in windows from `500×444` to `1080×1879` portrait and `1920×1200`.',
            zh: '分隔线检测与点击几何适配 `sidebar_list`、`message_area`、`composer_area` 的任意拖拽组合，覆盖 `76pt` 纯头像折叠侧栏、`123pt` 省略号窄侧栏到宽侧栏、`97pt` 矮消息区与高输入框，以及 `500×444` 到 `1080×1879` 竖屏、`1920×1200` 窗口。',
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
            en: 'Still built on the Accessibility tree, which WeChat 4.x hides. On WeChat 4.x use 0.4.0.',
            zh: '仍然基于无障碍控件树，而微信 4.x 把它隐藏了。微信 4.x 请使用 0.4.0。',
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
