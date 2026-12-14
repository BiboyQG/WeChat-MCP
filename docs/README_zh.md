<div align="center">

# WeChat MCP

运行在本机的微信 Mac 版 MCP 服务器。<br>
用 Apple Vision OCR 读取窗口画面，用模拟输入完成操作。

[官网](https://banghaochi.com/WeChat-MCP/) | [PyPI](https://pypi.org/project/wechat-mcp-server/) | [详细指南（英文）](detailed-guide.md) | [English](../README.md) | 中文

</div>

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/architecture-dark.svg">
    <img alt="WeChat MCP 工作原理：截取微信窗口，切分三栏布局和消息气泡，用 Apple Vision OCR 识别文字，把结果以 JSON 返回给 Agent；工具调用再通过 CGEvent 输入事件和 NSPasteboard 在窗口上执行操作。" src="assets/architecture-light.svg" width="100%">
  </picture>
</p>

微信 Mac 版 4.x 隐藏了无障碍控件树，Agent 查不到任何界面结构。WeChat MCP 改从窗口画面入手：按 `CGWindowID` 截取微信窗口，从截图里切分出三栏布局和每个消息气泡，用 Apple Vision OCR 识别文字，再通过 `CGEvent` 输入事件和 `NSPasteboard` 剪贴板执行操作。服务器只在你的 Mac 本地运行。

接入之后，Agent 可以处理微信里的文字、语音、图片和文件：不点开会话就能查看未读，读取和检索聊天记录，下载附件，回复和转发消息。转发默认只预演，不发送。

## 快速接入

准备工作：

- macOS，微信 Mac 版 `4.x+` 已启动并登录。界面语言可以是简体中文或 English，深色、浅色模式都支持。
- 已安装 [`uv`](https://docs.astral.sh/uv/)，它会自动准备 Python 3.12+。
- 在「系统设置 > 隐私与安全性」里，为终端或 MCP 宿主应用开启**辅助功能**和**录屏与系统录音**两项权限。详细指南里有[权限自检方法](detailed-guide.md#permissions)和[故障排查](detailed-guide.md#troubleshooting)。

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

也可以按所用的 Agent 手动执行下面的命令，执行后重启会话，工具才会加载。

### Claude Code

```bash
# 安装 Plugin：同时注册 wechat-mcp 服务器和 wechat skill
claude plugin install wechat-mcp --marketplace BiboyQG/WeChat-MCP

# 或者只注册 MCP 服务器（用户级），不安装 skill
claude mcp add -s user wechat-mcp -- uvx --from git+https://github.com/BiboyQG/WeChat-MCP wechat-mcp
```

### Codex

```bash
# 先注册 MCP 服务器，再安装 wechat skill
codex mcp add wechat-mcp -- uvx --from git+https://github.com/BiboyQG/WeChat-MCP wechat-mcp
mkdir -p ~/.agents/skills/wechat && curl -fsSL https://raw.githubusercontent.com/BiboyQG/WeChat-MCP/master/plugins/wechat-mcp/skills/wechat/SKILL.md -o ~/.agents/skills/wechat/SKILL.md
```

### Antigravity

```bash
# 先注册 MCP 服务器，再安装 wechat skill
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
      "args": [
        "--from",
        "git+https://github.com/BiboyQG/WeChat-MCP",
        "wechat-mcp"
      ]
    }
  }
}
```

想用 PyPI 上的正式版而不是 Git 最新代码，把 `git+https://github.com/BiboyQG/WeChat-MCP` 换成 `wechat-mcp-server` 即可。

</details>

## 工具

共 11 个工具：4 个只读，1 个把会话附件存到本地，6 个负责发送或修改。需要打开会话的工具会像你手动点开一样把该会话标为已读，`list_recent_chats` 和 `search_chat_messages` 不会打开任何会话。点击工具名可跳到[详细指南](detailed-guide.md#tools)里对应的签名、参数、返回结构和错误码。

| 工具 | 作用 |
| --- | --- |
| [`list_recent_chats`](detailed-guide.md#list_recent_chats) | 列出当前会话和侧栏里的最近会话，带未读数、@ 我和草稿标记、时间、消息预览。全程不点击，未读红点保持原样。 |
| [`fetch_messages_by_chat`](detailed-guide.md#fetch_messages_by_chat) | 打开会话并按时间从旧到新读取消息，用 `limit` / `offset` 翻页。群聊消息带发言人昵称，合并转发的聊天记录自动展开，语音不外放、直接转成文字。 |
| [`search_chat_messages`](detailed-guide.md#search_chat_messages) | 全文检索本地聊天记录，可以搜全部会话，也可以只搜一个会话。不切换当前会话，不清除未读红点。 |
| [`get_chat_info`](detailed-guide.md#get_chat_info) | 读取群聊资料（人数、群公告、成员、群备注、我的群昵称）或联系人资料（微信号、昵称、备注、标签、地区）。 |
| [`download_chat_media`](detailed-guide.md#download_chat_media) | 把会话里的图片或文件保存到本地，返回路径、MIME 类型和文件大小。 |
| [`reply_to_messages_by_chat`](detailed-guide.md#reply_to_messages_by_chat) | 发送一条或多条文字消息、最多 9 个本地文件或图片，也可以引用某条历史消息来回复。 |
| [`forward_message_by_chat`](detailed-guide.md#forward_message_by_chat) | 把文字、图片、视频、文件或卡片转发给 1 到 9 个会话。默认只预演：选好接收人后点取消，返回将要转发的内容。传 `confirm_forward=true` 才真正发送。 |
| [`edit_contact_info`](detailed-guide.md#edit_contact_info) | 修改或清空联系人的备注和描述。 |
| [`edit_group_chat_info`](detailed-guide.md#edit_group_chat_info) | 修改或清空群聊的本地备注（仅自己可见）和我在本群的昵称。 |
| [`publish_moment`](detailed-guide.md#publish_moment) | 发布朋友圈，内容可以是文字、最多 9 张按顺序排列的图片或 1 个视频。传 `publish=false` 只填好草稿，留给你确认。 |
| [`add_contact_by_wechat_id`](detailed-guide.md#add_contact_by_wechat_id) | 按微信号或手机号查找用户并发送好友申请，可以设置验证语、备注和隐私选项。 |

## Plugin 与 Skill

[`plugins/wechat-mcp`](../plugins/wechat-mcp/) 把服务器配置和一个 [`wechat` skill](../plugins/wechat-mcp/skills/wechat/SKILL.md) 打包在一起，适用于 Claude Code、Codex 和 Antigravity。Skill 告诉 Agent 该按什么顺序做事：先看未读再点开会话，用 `offset` 翻页而不是重复拉取，转发前先预演，凡是代表你做出承诺的消息，发送前先征求你的同意。

## 文档

- [详细指南（英文）](detailed-guide.md)：工具参考、HTTP 与 SSE 传输方式、环境变量、架构、本地开发、故障排查
- [Plugin 说明（英文）](../plugins/wechat-mcp/README.md)：插件包含的内容，以及各家 Agent 的安装方式

## 许可证

MIT，见 [LICENSE](../LICENSE)。
