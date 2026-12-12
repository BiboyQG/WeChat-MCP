<div align="center">

# WeChat MCP Server

[![Python 3.12+](https://img.shields.io/badge/python-3.12+-blue.svg)](https://www.python.org/downloads/)
[![MCP Compatible](https://img.shields.io/badge/MCP-compatible-green.svg)](https://modelcontextprotocol.io/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)

中文 | [English](../README.md)

</div>

一个基于 macOS 原生 Apple Vision OCR、动态二维窗口布局/气泡视觉分割与 Quartz/辅助功能事件注入的 MCP 服务器，专门适配隐藏了内部无障碍控件树（AX tree）的微信 Mac 4.x+，让 LLM 能够以编程方式稳定操控微信。

## 功能特性

- 📨 获取任何聊天（联系人或群组）的历史消息，支持基于 `limit` / `offset` 的无重复向上翻页
- ✍️ 基于聊天历史发送单条或多条连续气泡回复
- 📷 发布纯文字、最多 9 张保序图片或单视频朋友圈，并支持仅填充草稿模式（`publish=False`）
- 👥 通过微信号添加联系人并配置隐私选项
- 🔍 智能聊天搜索，支持精确名称匹配
- 🤖 5 个专门为微信自动化设计的 Claude Code 子代理

## 快速开始

### 安装

```bash
pip install wechat-mcp-server
```

### 在 Claude Code 中配置

```bash
# 如果通过 pip 安装
claude mcp add --transport stdio wechat-mcp -- wechat-mcp

# 如果使用 uv 进行开发
claude mcp add --transport stdio wechat-mcp -- uv --directory $(pwd) run wechat-mcp
```

<details>
<summary>在 Claude Desktop 中配置</summary>

```json
// 如果通过 pip 安装
{
  "mcpServers": {
    "wechat-mcp": {
      "type": "stdio",
      "command": "wechat-mcp"
    }
  }
}

// 如果使用 uv 进行开发
{
  "mcpServers": {
    "wechat-mcp": {
      "type": "stdio",
      "command": "uv",
      "args": [
        "--directory",
        "{path/to/wechat-mcp}",
        "run",
        "wechat-mcp"
      ],
    }
  }
}
```

</details>

<details>
<summary>在 Codex 中配置</summary>

```bash
# 如果通过 pip 安装
codex mcp add wechat-mcp -- wechat-mcp

# 如果使用 uv 进行开发
codex mcp add wechat-mcp -- uv --directory $(pwd) run wechat-mcp
```

</details>

### macOS 权限与界面设置

⚠️ **重要**：请为运行服务的终端（或 MCP 宿主应用）同时授予**辅助功能**与**录屏与系统录音**权限：

1. 打开 **系统设置 → 隐私与安全性 → 辅助功能**，添加并启用你的终端/宿主应用（Terminal.app、iTerm2、Ghostty、Claude 等）
2. 打开 **系统设置 → 隐私与安全性 → 录屏与系统录音**，添加并启用同一应用
3. 全面支持微信 Mac 版（`4.x+`）的 **简体中文** 与 **English** 界面语言，以及 **深色模式（Dark Mode）** 与 **浅色模式（Light Mode）** 全部四种搭配（同时支持中英文混合联系人、群名与聊天内容识别）
4. 使用服务器前确保微信正在运行（自动适配任意窗口尺寸、AeroSpace 等平铺窗口管理器、多显示器负坐标及 Mos 等滚轮反转工具）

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

- **`list_recent_chats`** - 只读获取当前打开的聊天标题与左侧最近会话列表
- **`fetch_messages_by_chat`** - 支持 `limit` / `offset` 无重复翻页获取聊天消息（省略 `chat_name` 时直接读取当前活跃会话）
- **`reply_to_messages_by_chat`** - 打开指定会话并发送单条或 `list[str]` 多条连续气泡回复
- **`add_contact_by_wechat_id`** - 通过微信号/手机号搜索并发送好友申请（支持验证语、备注及朋友圈权限配置）
- **`publish_moment`** - 发布纯文字、1–9 张保序图片或单视频朋友圈（或通过 `publish=False` 仅准备草稿）

完整的工具规格请查看[详细 API 文档](detailed-guide.md)。

## Claude Code 子代理

本项目包含 5 个专门为微信自动化设计的智能子代理。它们通过 Claude Code 实现对微信的自然语言控制。

### 可用的子代理

1. **聊天记录总结器** - 总结聊天历史并提取关键信息
2. **自动回复器** - 自动生成并发送合适的回复
3. **消息搜索器** - 在聊天历史中搜索特定内容
4. **多聊天监控器** - 监控多个聊天并优先处理消息
5. **聊天洞察分析器** - 分析关系动态和沟通模式

📖 [查看完整的子代理指南](../.claude/agents/README.md)

## 开发

### 使用 uv 进行本地设置

```bash
# 安装 uv
curl -LsSf https://astral.sh/uv/install.sh | sh

# 克隆并设置
git clone https://github.com/yourusername/WeChat-MCP.git
cd WeChat-MCP
uv sync

# 本地运行
uv run wechat-mcp --transport stdio
```

## 文档

- 📘 [详细指南](detailed-guide.md) - 完整的 API 文档和架构说明
- 🤖 [子代理指南](../.claude/agents/README.md) - 如何使用 Claude Code 子代理

## 系统要求

- macOS（使用原生 Apple Vision 框架、Quartz 单窗口截图与辅助功能 / `CGEvent` API）
- 已安装并运行微信 Mac 版（`4.x+`，支持 **简体中文 / 英文界面 × 深色 / 浅色模式**）
- Python 3.12+
- 终端 / MCP 宿主应用已开启 **辅助功能** 与 **录屏与系统录音** 权限

## 贡献

欢迎贡献！请随时提交 Pull Request。

## 许可证

MIT License - 详见 [LICENSE](../LICENSE) 文件
