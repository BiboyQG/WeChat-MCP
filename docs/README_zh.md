<div align="center">

# WeChat MCP

运行在本机的微信 Mac 版 MCP 服务器。<br>
在后台用 Apple Vision OCR 读取窗口画面，用窗口定向输入完成操作，不挪动你的鼠标。

[官网](https://banghaochi.com/WeChat-MCP/) | [PyPI](https://pypi.org/project/wechat-mcp-server/) | [详细指南（英文）](detailed-guide.md) | [English](../README.md) | 中文

</div>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/architecture-dark.svg">
  <img alt="动画演示：一个任务，五次 WeChat MCP 工具调用。list_recent_chats 不点击就查看未读会话；fetch_messages_by_chat 读取群聊消息并把语音转成文字；download_chat_media 把 PDF 存到本地；reply_to_messages_by_chat 引用回复并附上文件；forward_message_by_chat 预演转发，点取消，不发送。每次调用都是截取微信窗口，切分布局，用 Apple Vision OCR 识别文字，再通过 CGEvent 输入事件和 NSPasteboard 执行操作。" src="assets/architecture-light.svg" width="100%">
</picture>

## 快速接入

需要已启动并登录的微信 Mac 版 `4.2+`（最新稳定版；界面可以是简体中文或 English，深色、浅色模式都支持）、[`uv`](https://docs.astral.sh/uv/)，以及为终端或 MCP 宿主应用开启的**辅助功能**和**录屏与系统录音**两项[权限](detailed-guide.md#permissions)。

<details>
<summary><b>让 Agent 自己配置</b>：把这段提示词粘贴给 Claude Code、Codex 或 Antigravity</summary>

```text
请参考 https://raw.githubusercontent.com/BiboyQG/WeChat-MCP/master/README.md 为我当前的 macOS coding agent 配置 WeChat-MCP（https://github.com/BiboyQG/WeChat-MCP）：
1. 确认本机已安装 `uv`（`uvx`），运行以下命令预热运行环境并检查 macOS 权限：
   uvx --from git+https://github.com/BiboyQG/WeChat-MCP python -c "import Quartz, ApplicationServices as AS; print('Accessibility:', bool(AS.AXIsProcessTrusted()), 'ScreenRecording:', bool(Quartz.CGPreflightScreenCaptureAccess()))"
2. 自动识别你当前所在的 Agent 环境（Claude Code、Codex 或 Antigravity），按 README.md 中对应命令全局配置 `wechat-mcp` MCP Server 并安装内置的 `wechat` skill（`plugins/wechat-mcp/skills/wechat/SKILL.md`）。
3. 告诉我已完成的配置项、是否还需要在「系统设置 -> 隐私与安全性」中开启辅助功能或录屏权限，以及是否需要重启/刷新当前会话来激活 MCP 工具。
```

</details>

也可以执行所用 Agent 对应的命令，然后重启会话，工具才会加载：

```bash
# Claude Code：一个 Plugin，同时注册 MCP 服务器和 wechat skill
claude plugin install wechat-mcp --marketplace BiboyQG/WeChat-MCP

# Codex：先注册 MCP 服务器，再安装 wechat skill
codex mcp add wechat-mcp -- uvx --from git+https://github.com/BiboyQG/WeChat-MCP wechat-mcp
mkdir -p ~/.agents/skills/wechat && curl -fsSL https://raw.githubusercontent.com/BiboyQG/WeChat-MCP/master/plugins/wechat-mcp/skills/wechat/SKILL.md -o ~/.agents/skills/wechat/SKILL.md

# Antigravity：先注册 MCP 服务器，再安装 wechat skill
agy mcp add wechat-mcp -- uvx --from git+https://github.com/BiboyQG/WeChat-MCP wechat-mcp
mkdir -p ~/.gemini/config/skills/wechat && curl -fsSL https://raw.githubusercontent.com/BiboyQG/WeChat-MCP/master/plugins/wechat-mcp/skills/wechat/SKILL.md -o ~/.gemini/config/skills/wechat/SKILL.md
```

<details>
<summary><b>Claude Desktop 和其他 MCP 客户端</b>：<code>mcpServers</code> JSON 配置</summary>

```json
{
  "mcpServers": {
    "wechat-mcp": {
      "command": "uvx",
      "args": ["--from", "git+https://github.com/BiboyQG/WeChat-MCP", "wechat-mcp"]
    }
  }
}
```

想用 PyPI 上的正式版而不是 Git 最新代码，把 `git+https://github.com/BiboyQG/WeChat-MCP` 换成 `wechat-mcp-server` 即可。

</details>

## 工具

点击工具名可跳到它的签名和返回结构，通用错误码见[约定](detailed-guide.md#conventions)。工具全程优先在后台定向执行，不抢焦点、不挪动鼠标光标，仅在 macOS `WindowServer` 强制要求前台活跃态的少数浮层与系统文件面板上短暂借用焦点（自动避开用户正在敲键盘的瞬间）并立即切回原应用。打开会话会像手动点开一样把它标为已读，`list_recent_chats` 和 `search_chat_messages` 不会打开任何会话。

| 工具 | 作用 |
| --- | --- |
| [`list_recent_chats`](detailed-guide.md#list_recent_chats) | 列出侧栏会话的未读数、ISO 化最后消息时间、按最后活跃日期 `last_active_on` / `offset` 筛选和消息预览，全程不点击。 |
| [`fetch_messages_by_chat`](detailed-guide.md#fetch_messages_by_chat) | 分页读取会话消息，带时间戳、群成员昵称和语音转写文字。 |
| [`search_chat_messages`](detailed-guide.md#search_chat_messages) | 检索本地聊天记录，可只搜一个会话，不打开任何会话。 |
| [`search_chat_history`](detailed-guide.md#search_chat_history) | 按日期范围或分类标签（文件、图片与视频、链接、音乐、小程序、视频号）浏览或检索会话记录。 |
| [`get_chat_info`](detailed-guide.md#get_chat_info) | 读取群公告和群成员，或联系人的资料卡。 |
| [`download_chat_media`](detailed-guide.md#download_chat_media) | 把会话或合并转发记录里的图片或文件存到本地，返回路径、类型和大小。 |
| [`read_chat_link`](detailed-guide.md#read_chat_link) | 提取会话或合并转发记录里链接卡片的完整 URL 与网页正文。 |
| [`reply_to_messages_by_chat`](detailed-guide.md#reply_to_messages_by_chat) | 发送文字、最多 9 个本地文件或图片，或引用消息回复。 |
| [`forward_message_by_chat`](detailed-guide.md#forward_message_by_chat) | 把消息转发给 1 到 9 个会话。不传 `confirm_forward=true` 只预演。 |
| [`edit_contact_info`](detailed-guide.md#edit_contact_info) | 修改或清空联系人的备注和描述。 |
| [`edit_group_chat_info`](detailed-guide.md#edit_group_chat_info) | 修改或清空仅自己可见的群备注和我在本群的昵称。 |
| [`read_moments`](detailed-guide.md#read_moments) | 分页读取朋友圈时间线或指定好友 / 自己的相册，带点赞与评论回复列表。 |
| [`interact_moment`](detailed-guide.md#interact_moment) | 对朋友圈点赞、取消赞、留言或回复留言。不传 `confirm=true` 只预演。 |
| [`publish_moment`](detailed-guide.md#publish_moment) | 发朋友圈：文字、最多 9 张图片或 1 个视频。`publish=false` 只留草稿。 |
| [`add_contact_by_wechat_id`](detailed-guide.md#add_contact_by_wechat_id) | 按微信号或手机号发送好友申请。 |

[Plugin](../plugins/wechat-mcp/) 附带的 [`wechat` skill](../plugins/wechat-mcp/skills/wechat/SKILL.md) 让 Agent 先看未读再点开会话，转发前先预演，代表你做出承诺的消息发送前先征求同意。传输方式、配置项、架构和故障排查见[详细指南（英文）](detailed-guide.md)。许可证：[MIT](../LICENSE)。
