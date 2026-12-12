<div align="center">

# WeChat MCP Server

[![Python 3.12+](https://img.shields.io/badge/python-3.12+-blue.svg)](https://www.python.org/downloads/)
[![PyPI version](https://img.shields.io/pypi/v/wechat-mcp-server.svg)](https://pypi.org/project/wechat-mcp-server/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)

[中文](docs/README_zh.md) | English

</div>

An MCP server that automates WeChat 4.x+ on macOS using native Apple Vision OCR, dynamic 2D window layout/bubble detection, and Accessibility/Quartz input synthesis — working even though WeChat 4.x hides its internal Accessibility widget tree.

## Features

- 📨 Fetch recent messages from any chat (contact or group) with non-overlapping `limit`/`offset` pagination
- ✍️ Send single or multi-bubble conversational replies based on chat history
- 📷 Publish Moments posts with text, up to 9 ordered photos, or a video (plus optional draft-only mode)
- 👥 Add contacts using WeChat ID with configurable privacy
- 🔍 Smart chat search with exact name matching
- 🤖 5 specialized Claude Code sub-agents for smart WeChat automation

## Quick Start

### Installation

```bash
pip install wechat-mcp-server
```

### Setup with Claude Code

```bash
# If installed via pip
claude mcp add --transport stdio wechat-mcp -- wechat-mcp

# If using uv for development
claude mcp add --transport stdio wechat-mcp -- uv --directory $(pwd) run wechat-mcp
```

<details>
<summary>Setup with Claude Desktop</summary>

```json
// If installed via pip
{
  "mcpServers": {
    "wechat-mcp": {
      "type": "stdio",
      "command": "wechat-mcp"
    }
  }
}

// If using uv for development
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
<summary>Setup with Codex</summary>

```bash
# If installed via pip
codex mcp add wechat-mcp -- wechat-mcp

# If using uv for development
codex mcp add wechat-mcp -- uv --directory $(pwd) run wechat-mcp
```

</details>

### macOS Permissions & UI Settings

⚠️ **Important**: Grant **both** Accessibility and Screen Recording permissions to your terminal (or MCP host app):

1. Open **System Settings → Privacy & Security → Accessibility** and enable your terminal / MCP host app (Terminal.app, iTerm2, Ghostty, Claude, etc.)
2. Open **System Settings → Privacy & Security → Screen & System Audio Recording** and enable the same app
3. WeChat for Mac (`4.x+`) supports **English** and **Simplified Chinese (`简体中文`)** UI languages in both **Dark Mode** and **Light Mode** (all 4 combinations, plus mixed Chinese/English contact names and messages)
4. Ensure WeChat is running before using the server (arbitrary window sizes, tiling WMs such as AeroSpace, multi-monitor setups, and scroll tools such as Mos are supported automatically)

## Usage

### Basic Commands

```bash
# Run with default stdio transport
wechat-mcp --transport stdio

# Run with HTTP transport
wechat-mcp --transport streamable-http --host 127.0.0.1 --port 8000

# Run with SSE transport
wechat-mcp --transport sse --host 127.0.0.1 --port 8000
```

### Available MCP Tools

- **`list_recent_chats`** - Inspect the currently active chat and visible recent sessions in the left sidebar (read-only)
- **`fetch_messages_by_chat`** - Fetch chat messages with non-overlapping `limit` / `offset` pagination (or read the currently open chat when `chat_name` is omitted)
- **`reply_to_messages_by_chat`** - Open a chat and send a single reply or a `list[str]` of sequential message bubbles
- **`add_contact_by_wechat_id`** - Search a WeChat ID / phone number and send a friend request with configurable remark and privacy
- **`publish_moment`** - Publish a Moments post with text, up to 9 ordered local images, or 1 video (or stage an unposted draft via `publish=False`)

See [detailed API documentation](docs/detailed-guide.md) for full tool specifications.

## Claude Code Sub-Agents

This project includes 5 intelligent sub-agents designed specifically for WeChat automation. They enable natural language control of WeChat through Claude Code.

### Available Sub-Agents

1. **Chat-summarizer** - Summarize chat history and extract key information
2. **Auto-replier** - Auto-generate and send appropriate replies
3. **Message-searcher** - Search chat history for specific content
4. **Multi-chat-checker** - Monitor multiple chats and prioritize messages
5. **Chat-insights** - Analyze relationship dynamics and communication patterns

📖 [View complete sub-agents guide](.claude/agents/README.md)

## Development

### Local Setup with uv

```bash
# Install uv
curl -LsSf https://astral.sh/uv/install.sh | sh

# Clone and setup
git clone https://github.com/yourusername/WeChat-MCP.git
cd WeChat-MCP
uv sync

# Run locally
uv run wechat-mcp --transport stdio
```

## Documentation

- 📘 [Detailed Guide](docs/detailed-guide.md) - Complete API documentation and architecture
- 🤖 [Sub-Agents Guide](.claude/agents/README.md) - How to use Claude Code sub-agents

## Requirements

- macOS (Apple Vision framework, Quartz `CGWindow` capture, and Accessibility / `CGEvent` APIs)
- WeChat for Mac (`4.x+`) installed and running (**English** or **Simplified Chinese** UI, **Dark Mode** or **Light Mode**)
- Python 3.12+
- **Accessibility** and **Screen Recording** permissions granted to the terminal / MCP host app

## Contributing

Contributions are welcome! Please feel free to submit a Pull Request.

## License

MIT License - see [LICENSE](LICENSE) file for details
