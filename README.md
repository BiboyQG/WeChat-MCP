<div align="center">

# WeChat MCP Server

[![Python 3.12+](https://img.shields.io/badge/python-3.12+-blue.svg)](https://www.python.org/downloads/)
[![PyPI version](https://img.shields.io/pypi/v/wechat-mcp-server.svg)](https://pypi.org/project/wechat-mcp-server/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)

[中文](docs/README_zh.md) | English

</div>

An MCP server that automates WeChat 4.x+ on macOS using native Apple Vision OCR, dynamic 2D window layout/bubble detection, and Accessibility/Quartz input synthesis — working even though WeChat 4.x hides its internal Accessibility widget tree.

> **Platform requirement**: **macOS only** (Apple Vision + Quartz `CGWindow` + Accessibility APIs) with **WeChat for Mac `4.x+`** and **Python 3.12+** (or `uv`). Windows and Linux are not supported.

## Features

- 📥 Zero-click inbox triage (`list_recent_chats`) with unread red badges/counts (`"number"` vs `"dot"`), `[Someone@me]` / `[Draft]` flags, timestamps, message previews, and optional downward sidebar scrolling (`limit`, `unread_only`)
- 📨 Fetch recent messages from any chat (contact or group, with sparse `sender_name` attribution on group `"OTHER"` messages) using non-overlapping `limit`/`offset` pagination, automatic expansion of forwarded multi-message (`Chat History` / `聊天记录`) bundles, and silent native voice-message transcription (`Audio to Text` / `语音转文字`)
- 🖼️ Download image bubbles and file attachment cards from chats to local files (`download_chat_media`) so multimodal agents can inspect photos, screenshots, PDFs, and documents directly
- ✍️ Send single, multi-bubble, local file/image (`file_paths`), or quoted replies targeting earlier messages in chat history, or forward existing text bubbles, images, videos, file cards, and `Chat History` / link cards to `1..9` chats (`forward_message_by_chat`, dry-run-gated by default)
- 🏷️ Inspect read-only contact & group metadata (`get_chat_info`: group member count, `Group Notice`, visible members, local remark & group alias, or contact WeChat ID, nickname, remark, description, tags, region, source) and edit 1-on-1 contact remarks/descriptions or group local remarks & aliases
- 📷 Publish Moments posts with text, up to 9 ordered photos, or a video (plus optional draft-only mode)
- 👥 Add contacts using WeChat ID with configurable privacy
- 🔍 Read-only local full-text chat history search (`search_chat_messages`) across all chats or within one chat without switching the active conversation or clearing unread badges
- 🧩 Bundled **Plugin + `wechat` Skill** (`plugins/wechat-mcp/`) for Claude Code, Codex, and Antigravity

## Quick Setup

### Option 1: Paste to Your Coding Agent (Recommended)

Copy and paste the prompt below into **Claude Code**, **Codex**, or **Antigravity** — your agent will read this repository, configure the `wechat-mcp` MCP server + `wechat` workflow skill for itself, pre-warm `uvx`, and check macOS permissions automatically:

```text
Set up WeChat-MCP (https://github.com/BiboyQG/WeChat-MCP) for my current coding agent on macOS by following https://raw.githubusercontent.com/BiboyQG/WeChat-MCP/master/README.md:
1. Ensure `uv` (`uvx`) is installed, then pre-warm the runtime and check macOS permissions by running:
   uvx --from git+https://github.com/BiboyQG/WeChat-MCP python -c "import Quartz, ApplicationServices as AS; print('Accessibility:', bool(AS.AXIsProcessTrusted()), 'ScreenRecording:', bool(Quartz.CGPreflightScreenCaptureAccess()))"
2. Detect which coding agent environment you are running in (Claude Code, Codex, or Antigravity) and run the matching setup commands from README.md to install both the `wechat-mcp` MCP server and the `wechat` skill (`plugins/wechat-mcp/skills/wechat/SKILL.md`).
3. Report what you configured, whether Accessibility or Screen Recording still needs to be enabled in System Settings -> Privacy & Security, and whether I need to reload/restart this session to activate the MCP tools.
```

### Option 2: One-Line CLI Setup

Requires [`uv`](https://docs.astral.sh/uv/) (`curl -LsSf https://astral.sh/uv/install.sh | sh`) on macOS with WeChat for Mac (`4.x+`) installed.

#### Claude Code

```bash
# Install full plugin (registers both the wechat-mcp MCP server and the wechat skill)
claude plugin install wechat-mcp --marketplace BiboyQG/WeChat-MCP
# (Or inside an interactive Claude Code session: /plugin install wechat-mcp --marketplace BiboyQG/WeChat-MCP)

# Or register only the MCP server at user scope
claude mcp add -s user wechat-mcp -- uvx --from git+https://github.com/BiboyQG/WeChat-MCP wechat-mcp
```

#### Codex

```bash
# Register the global MCP server + install the universal wechat skill
codex mcp add wechat-mcp -- uvx --from git+https://github.com/BiboyQG/WeChat-MCP wechat-mcp
mkdir -p ~/.agents/skills/wechat && curl -fsSL https://raw.githubusercontent.com/BiboyQG/WeChat-MCP/master/plugins/wechat-mcp/skills/wechat/SKILL.md -o ~/.agents/skills/wechat/SKILL.md
```

#### Antigravity (`agy`)

```bash
# Register the global MCP server + install the wechat skill
agy mcp add wechat-mcp -- uvx --from git+https://github.com/BiboyQG/WeChat-MCP wechat-mcp
mkdir -p ~/.gemini/config/skills/wechat && curl -fsSL https://raw.githubusercontent.com/BiboyQG/WeChat-MCP/master/plugins/wechat-mcp/skills/wechat/SKILL.md -o ~/.gemini/config/skills/wechat/SKILL.md

# (Or if you cloned this repository locally, install the bundled plugin in one step:)
# agy plugin install ./plugins/wechat-mcp
```

<details>
<summary>Setup with Claude Desktop / Raw MCP JSON</summary>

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

> **Tip**: If you installed a release from PyPI (`pip install wechat-mcp-server` / `uv tool install wechat-mcp-server`), you can also replace `"git+https://github.com/BiboyQG/WeChat-MCP"` with `"wechat-mcp-server"`, or run `"wechat-mcp"` directly.

</details>

### macOS Permissions & UI Settings

⚠️ **Important**: Grant **both** Accessibility and Screen Recording permissions to your terminal (or MCP host app):

1. Open **System Settings → Privacy & Security → Accessibility** and enable your terminal / MCP host app (Terminal.app, iTerm2, Ghostty, Claude, etc.)
2. Open **System Settings → Privacy & Security → Screen & System Audio Recording** and enable the same app
3. WeChat for Mac (`4.x+`) supports **English** and **Simplified Chinese (`简体中文`)** UI languages in both **Dark Mode** and **Light Mode** (all 4 combinations, plus mixed Chinese/English contact names and messages)
4. Ensure WeChat is running before using the server (arbitrary window sizes and internal pane splitters, tiling WMs such as AeroSpace, multi-monitor setups, and scroll tools such as Mos are supported automatically)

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

- **`list_recent_chats`** - Zero-click inbox triage of the active chat and recent sidebar sessions (`chat_name`, `time`, `preview`, `unread`, `unread_badge`, `unread_count`, `mentioned_me`, `has_draft`, with optional `limit` & `unread_only` scrolling)
- **`fetch_messages_by_chat`** - Fetch chat messages with non-overlapping `limit` / `offset` pagination, sparse group `sender_name` attribution on `"OTHER"` bubbles, automatic forwarded `Chat History` / `聊天记录` expansion (`expand_forwarded=True`), and native WeChat voice-message transcription (`transcribe_voice=True` via `Audio to Text` / `语音转文字` with zero audio playback, or omit `chat_name` to read the open chat)
- **`search_chat_messages`** - Search WeChat's local full-text chat history globally or within a single `chat_name` (`limit`, `offset`, `max_chats`) in 100% read-only `newest_first` order without switching the active chat or clearing unread red badges
- **`get_chat_info`** - Read-only contact, group, or built-in chat metadata via the `Chat Info` (`...`) drawer (group `member_count`, `group_name`, `group_notice`, `group_remark`, `my_alias_in_group`, `members`, or contact `wechat_id`, `nickname`, `remark`, `description`, `tags`, `region`, `source`, plus mute/pin toggles)
- **`download_chat_media`** - Save an image bubble or file attachment card from a chat to a local directory (`query`, `media_type`, `sender`, `occurrence`, `output_dir`) and return its `saved_path`, `mime_type`, `size_bytes`, and image `width`/`height`
- **`reply_to_messages_by_chat`** - Open a chat and send a single reply, a `list[str]` of sequential bubbles, `1..9` local files/images (`file_paths`), or a quoted reply targeting an earlier message (`quote_message`, `quote_sender`, `quote_occurrence`)
- **`forward_message_by_chat`** - Forward a text bubble, image/screenshot, video, file card, or link/forwarded `Chat History` card from `from_chat_name` (or the active chat) to `1..9` target chats (`to_chat_name`) with optional `leave_message` and a `confirm_forward=False` dry-run safety gate by default
- **`edit_contact_info`** - Edit or clear a 1-on-1 contact's remark (`remark`) and/or description (`description`)
- **`edit_group_chat_info`** - Edit or clear a group chat's private local remark (`group_remark`, visible only to you) and/or your own nickname in the group (`my_alias_in_group`)
- **`add_contact_by_wechat_id`** - Search a WeChat ID / phone number and send a friend request with configurable remark and privacy
- **`publish_moment`** - Publish a Moments post with text, up to 9 ordered local images, or 1 video (or stage an unposted draft via `publish=False`)

See [detailed API documentation](docs/detailed-guide.md) for full tool specifications.

## Development

### Local Setup with uv

```bash
# Install uv
curl -LsSf https://astral.sh/uv/install.sh | sh

# Clone and setup
git clone https://github.com/BiboyQG/WeChat-MCP.git
cd WeChat-MCP
uv sync

# Run locally
uv run wechat-mcp --transport stdio
```

## Documentation

- 📘 [Detailed Guide](docs/detailed-guide.md) - Complete API documentation and architecture
- 🧩 [Plugin & Skill Bundle](plugins/wechat-mcp/README.md) - Bundled MCP config and [`SKILL.md`](plugins/wechat-mcp/skills/wechat/SKILL.md) for Claude Code, Codex, and Antigravity

## Requirements

- macOS (Apple Vision framework, Quartz `CGWindow` capture, and Accessibility / `CGEvent` APIs)
- WeChat for Mac (`4.x+`) installed and running (**English** or **Simplified Chinese** UI, **Dark Mode** or **Light Mode**)
- Python 3.12+
- **Accessibility** and **Screen Recording** permissions granted to the terminal / MCP host app

## Contributing

Contributions are welcome! Please feel free to submit a Pull Request.

## License

MIT License - see [LICENSE](LICENSE) file for details
