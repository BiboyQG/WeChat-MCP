<div align="center">

# WeChat MCP Server

[![Python 3.12+](https://img.shields.io/badge/python-3.12+-blue.svg)](https://www.python.org/downloads/)
[![PyPI version](https://img.shields.io/pypi/v/wechat-mcp-server.svg)](https://pypi.org/project/wechat-mcp-server/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)

中文 | [English](../README.md)

</div>

一个基于 macOS 原生 Apple Vision OCR、动态二维窗口布局/气泡视觉分割与 Quartz/辅助功能事件注入的 MCP 服务器，专门适配隐藏了内部无障碍控件树（AX tree）的微信 Mac 4.x+，让 LLM 能够以编程方式稳定操控微信。

> **平台要求**：**仅支持 macOS**（依赖 Apple Vision、Quartz 单窗口截图与辅助功能 API），需安装 **微信 Mac 版 `4.x+`** 及 **Python 3.12+**（或 `uv`）；不支持 Windows 与 Linux。

## 功能特性

- 📥 零点击收件箱分拣（`list_recent_chats`）：不消红点即可读取未读数字角标/免打扰红点（`unread_badge` / `unread_count`）、`[有人@我]`（`mentioned_me`）、`[草稿]`（`has_draft`）、时间戳与消息预览，并支持 `limit` / `unread_only` 侧栏按需滚动与自动回顶
- 📨 获取任何聊天（联系人或群组，群聊 `"OTHER"` 消息自动附带稀疏 `sender_name` 发言人昵称）的历史消息，支持基于 `limit` / `offset` 的无重复向上翻页、合并转发聊天记录（`Chat History` / `聊天记录`）自动展开读取与微信原生语音消息静音转文字（`Audio to Text` / `语音转文字`）
- 🖼️ 将聊天中的图片气泡与文件卡片保存到本地（`download_chat_media`），返回绝对路径与媒体元数据，供多模态 Agent 直接查看照片、截图、PDF 与文档
- ✍️ 发送单条、多条连续气泡、本地文件/图片（`file_paths`）或引用指定历史消息回复，并支持将已有文本、图片、视频、文件卡、链接/合并聊天记录卡片原生转发至 `1..9` 个会话（`forward_message_by_chat`，默认带 `confirm_forward=False` 干跑确认门控）
- 🏷️ 只读查看联系人与群聊详情（`get_chat_info`：群人数、`群公告`、群成员列表、群备注与本人群昵称，以及单聊微信号、原昵称、备注、描述、标签、地区、来源与免打扰/置顶状态），或修改单聊备注/描述、群聊本地备注与本人在群内的昵称
- 📷 发布纯文字、最多 9 张保序图片或单视频朋友圈，并支持仅填充草稿模式（`publish=False`）
- 👥 通过微信号添加联系人并配置隐私选项
- 🔍 零清未读只读本地聊天记录全文检索（`search_chat_messages`），支持跨全库公平配额检索或单会话 `offset` 翻页，不切换主窗口当前会话、不清除任何未读红点
- 🧩 内置跨平台 **Plugin + `wechat` Skill**（`plugins/wechat-mcp/`），一键适配 Claude Code、Codex 与 Antigravity

## 快速接入（Quick Setup）

### 方式一：复制粘贴给你的 Coding Agent 自动配好（推荐）

将下面这段话直接复制粘贴给 **Claude Code**、**Codex** 或 **Antigravity**，Agent 会自动阅读本仓库说明、按自身运行环境注册 `wechat-mcp` MCP 服务与 `wechat` 工作流技能、预热 `uvx` 缓存并检查 macOS 权限：

```text
请参考 https://raw.githubusercontent.com/BiboyQG/WeChat-MCP/master/README.md 为我当前的 macOS coding agent 配置 WeChat-MCP（https://github.com/BiboyQG/WeChat-MCP）：
1. 确认本机已安装 `uv`（`uvx`），运行以下命令预热运行环境并检查 macOS 权限：
   uvx --from git+https://github.com/BiboyQG/WeChat-MCP python -c "import Quartz, ApplicationServices as AS; print('Accessibility:', bool(AS.AXIsProcessTrusted()), 'ScreenRecording:', bool(Quartz.CGPreflightScreenCaptureAccess()))"
2. 自动识别你当前所在的 Agent 环境（Claude Code、Codex 或 Antigravity），按 README.md 中对应命令全局配置 `wechat-mcp` MCP Server 并安装内置的 `wechat` skill（`plugins/wechat-mcp/skills/wechat/SKILL.md`）。
3. 告诉我已完成的配置项、是否还需要在「系统设置 -> 隐私与安全性」中开启辅助功能或录屏权限，以及是否需要重启/刷新当前会话来激活 MCP 工具。
```

### 方式二：各家 CLI 一行命令安装

需在 macOS 上安装微信 Mac 版（`4.x+`）及 [`uv`](https://docs.astral.sh/uv/)（`curl -LsSf https://astral.sh/uv/install.sh | sh`）。

#### Claude Code

```bash
# 一键安装完整 Plugin（同时注册 wechat-mcp MCP 服务与 wechat 技能）
claude plugin install wechat-mcp --marketplace BiboyQG/WeChat-MCP
# （或在 Claude Code 交互界面内直接输入：/plugin install wechat-mcp --marketplace BiboyQG/WeChat-MCP）

# 或仅在用户全局范围注册 MCP 服务
claude mcp add -s user wechat-mcp -- uvx --from git+https://github.com/BiboyQG/WeChat-MCP wechat-mcp
```

#### Codex

```bash
# 全局注册 MCP 服务 + 安装通用 wechat 技能
codex mcp add wechat-mcp -- uvx --from git+https://github.com/BiboyQG/WeChat-MCP wechat-mcp
mkdir -p ~/.agents/skills/wechat && curl -fsSL https://raw.githubusercontent.com/BiboyQG/WeChat-MCP/master/plugins/wechat-mcp/skills/wechat/SKILL.md -o ~/.agents/skills/wechat/SKILL.md
```

#### Antigravity (`agy`)

```bash
# 全局注册 MCP 服务 + 安装 wechat 技能
agy mcp add wechat-mcp -- uvx --from git+https://github.com/BiboyQG/WeChat-MCP wechat-mcp
mkdir -p ~/.gemini/config/skills/wechat && curl -fsSL https://raw.githubusercontent.com/BiboyQG/WeChat-MCP/master/plugins/wechat-mcp/skills/wechat/SKILL.md -o ~/.gemini/config/skills/wechat/SKILL.md

# （若已将本仓库克隆到本地，也可直接一键安装完整 Plugin：）
# agy plugin install ./plugins/wechat-mcp
```

<details>
<summary>在 Claude Desktop / 原生 MCP JSON 中配置</summary>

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

> **提示**：若已通过 PyPI 安装正式发布包（`pip install wechat-mcp-server` / `uv tool install wechat-mcp-server`），也可将 `"git+https://github.com/BiboyQG/WeChat-MCP"` 替换为 `"wechat-mcp-server"`。

</details>

### macOS 权限与界面设置

⚠️ **重要**：请为运行服务的终端（或 MCP 宿主应用）同时授予**辅助功能**与**录屏与系统录音**权限：

1. 打开 **系统设置 → 隐私与安全性 → 辅助功能**，添加并启用你的终端/宿主应用（Terminal.app、iTerm2、Ghostty、Claude 等）
2. 打开 **系统设置 → 隐私与安全性 → 录屏与系统录音**，添加并启用同一应用
3. 全面支持微信 Mac 版（`4.x+`）的 **简体中文** 与 **English** 界面语言，以及 **深色模式（Dark Mode）** 与 **浅色模式（Light Mode）** 全部四种搭配（同时支持中英文混合联系人、群名与聊天内容识别）
4. 使用服务器前确保微信正在运行（自动适配任意窗口尺寸与内部分栏比例、AeroSpace 等平铺窗口管理器、多显示器负坐标及 Mos 等滚轮反转工具）

## 使用方法

### 基本命令

```bash
# 使用默认的 stdio 传输方式运行
wechat-mcp --transport stdio

# 使用 HTTP 传输方式运行
wechat-mcp --transport streamable-http --host 127.0.0.1 --port 8000

# 使用 SSE 传输方式运行
wechat-mcp --transport sse --host 127.0.0.1 --port 8000
```

### 可用的 MCP 工具

- **`list_recent_chats`** - 零点击只读分拣当前打开会话与左侧最近会话（含未读数字/免打扰红点、`@我`、草稿标记、时间、消息预览，支持 `limit` / `unread_only` 侧栏滚动并自动回顶）
- **`fetch_messages_by_chat`** - 支持 `limit` / `offset` 无重复翻页获取聊天消息（群聊 `"OTHER"` 气泡稀疏附带 `sender_name`），默认自动展开合并转发聊天记录（`expand_forwarded=True`）并触发微信原生语音转文字（`transcribe_voice=True`，全程静音不外放音频；省略 `chat_name` 时直接读取当前活跃会话）
- **`search_chat_messages`** - 100% 只读检索微信本地聊天记录（支持跨全库 `max_chats` 公平配额或指定 `chat_name` + `offset` 翻页，按 `newest_first` 时间倒序返回匹配消息与命中会话汇总，绝不切换主会话或消除未读红点）
- **`get_chat_info`** - 只读读取联系人、群聊或内置会话详情（群人数、公共群名、只读群公告摘要、群本地备注、我的群昵称、可见成员列表，或联系人微信号、原昵称、备注、描述、标签、地区、来源及免打扰/置顶开关，自动关闭抽屉）
- **`download_chat_media`** - 将聊天中的图片气泡或文件卡片下载保存到本地目录（支持 `query`、`media_type`、`sender`、`occurrence`、`output_dir`），返回 `saved_path`、`mime_type`、`size_bytes` 及图片宽高
- **`reply_to_messages_by_chat`** - 打开指定会话并发送单条、`list[str]` 多条连续气泡、`1..9` 个本地文件/图片（`file_paths`），或引用指定历史消息（`quote_message`、`quote_sender`、`quote_occurrence`）的回复
- **`forward_message_by_chat`** - 将 `from_chat_name`（或当前打开会话）中的文本气泡、图片/截图、视频、文件卡或链接/合并聊天记录卡片原生转发给 `1..9` 个目标会话（`to_chat_name`），支持附带留言 `leave_message`，默认启用 `confirm_forward=False` 干跑安全门控（实机核验源消息与全部接收人后自动点取消，确认后设 `confirm_forward=True` 实发）
- **`edit_contact_info`** - 修改或清空单聊联系人的备注（`remark`）与描述（`description`）
- **`edit_group_chat_info`** - 修改或清空群聊的本地备注（`group_remark`，仅自己可见，不改动公共群名）与自己在群里的昵称（`my_alias_in_group`）
- **`add_contact_by_wechat_id`** - 通过微信号/手机号搜索并发送好友申请（支持验证语、备注及朋友圈权限配置）
- **`publish_moment`** - 发布纯文字、1–9 张保序图片或单视频朋友圈（或通过 `publish=False` 仅准备草稿）

完整的工具规格请查看[详细 API 文档](detailed-guide.md)。

## 开发

### 使用 uv 进行本地设置

```bash
# 安装 uv
curl -LsSf https://astral.sh/uv/install.sh | sh

# 克隆并设置
git clone https://github.com/BiboyQG/WeChat-MCP.git
cd WeChat-MCP
uv sync

# 本地运行
uv run wechat-mcp --transport stdio
```

## 文档

- 📘 [详细指南](detailed-guide.md) - 完整的 API 文档和架构说明
- 🧩 [Plugin 与 Skill 说明](../plugins/wechat-mcp/README.md) - 跨 Claude Code、Codex 与 Antigravity 的插件及 [`SKILL.md`](../plugins/wechat-mcp/skills/wechat/SKILL.md)

## 系统要求

- macOS（使用原生 Apple Vision 框架、Quartz 单窗口截图与辅助功能 / `CGEvent` API）
- 已安装并运行微信 Mac 版（`4.x+`，支持 **简体中文 / 英文界面 × 深色 / 浅色模式**）
- Python 3.12+
- 终端 / MCP 宿主应用已开启 **辅助功能** 与 **录屏与系统录音** 权限

## 贡献

欢迎贡献！请随时提交 Pull Request。

## 许可证

MIT License - 详见 [LICENSE](../LICENSE) 文件
