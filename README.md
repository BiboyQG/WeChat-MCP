<div align="center">

# WeChat MCP

A local MCP server for WeChat on macOS.<br>
It reads WeChat in the background with Apple Vision OCR and acts through window-routed input without moving your cursor.

[Website](https://banghaochi.com/WeChat-MCP/) | [PyPI](https://pypi.org/project/wechat-mcp-server/) | [Detailed Guide](docs/detailed-guide.md) | English | [中文](docs/README_zh.md)

</div>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/architecture-dark.svg">
  <img alt="Animated walkthrough of one task in five WeChat MCP tool calls. list_recent_chats triages unread chats without clicking. fetch_messages_by_chat reads a group chat and transcribes a voice note. download_chat_media saves a PDF to disk. reply_to_messages_by_chat sends a quoted reply with a file. forward_message_by_chat dry-runs a forward, clicks Cancel, and sends nothing. Each call captures the WeChat window, segments it, reads it with Apple Vision OCR, and acts through CGEvent input and NSPasteboard." src="docs/assets/architecture-light.svg" width="100%">
</picture>

## Quick setup

Requires WeChat for Mac `4.2+` (latest stable release), running and signed in (English or 简体中文 UI, Light or Dark Mode), [`uv`](https://docs.astral.sh/uv/), and the **Accessibility** and **Screen & System Audio Recording** [permissions](docs/detailed-guide.md#permissions) for your terminal or MCP host app.

<details>
<summary><b>Let your agent set it up</b>: paste this prompt into Claude Code, Codex, or Antigravity</summary>

```text
Set up WeChat-MCP (https://github.com/BiboyQG/WeChat-MCP) for my current coding agent on macOS by following https://raw.githubusercontent.com/BiboyQG/WeChat-MCP/master/README.md:
1. Ensure `uv` (`uvx`) is installed, then pre-warm the runtime and check macOS permissions by running:
   uvx --from git+https://github.com/BiboyQG/WeChat-MCP python -c "import Quartz, ApplicationServices as AS; print('Accessibility:', bool(AS.AXIsProcessTrusted()), 'ScreenRecording:', bool(Quartz.CGPreflightScreenCaptureAccess()))"
2. Detect which coding agent environment you are running in (Claude Code, Codex, or Antigravity) and run the matching setup commands from README.md to install both the `wechat-mcp` MCP server and the `wechat` skill (`plugins/wechat-mcp/skills/wechat/SKILL.md`).
3. Report what you configured, whether Accessibility or Screen Recording still needs to be enabled in System Settings -> Privacy & Security, and whether I need to reload/restart this session to activate the MCP tools.
```

</details>

Or run the commands for your agent, then restart its session so the tools load:

```bash
# Claude Code: one plugin with the MCP server and the wechat skill
claude plugin install wechat-mcp --marketplace BiboyQG/WeChat-MCP

# Codex: the MCP server, then the wechat skill
codex mcp add wechat-mcp -- uvx --from git+https://github.com/BiboyQG/WeChat-MCP wechat-mcp
mkdir -p ~/.agents/skills/wechat && curl -fsSL https://raw.githubusercontent.com/BiboyQG/WeChat-MCP/master/plugins/wechat-mcp/skills/wechat/SKILL.md -o ~/.agents/skills/wechat/SKILL.md

# Antigravity: the MCP server, then the wechat skill
agy mcp add wechat-mcp -- uvx --from git+https://github.com/BiboyQG/WeChat-MCP wechat-mcp
mkdir -p ~/.gemini/config/skills/wechat && curl -fsSL https://raw.githubusercontent.com/BiboyQG/WeChat-MCP/master/plugins/wechat-mcp/skills/wechat/SKILL.md -o ~/.gemini/config/skills/wechat/SKILL.md
```

<details>
<summary><b>Claude Desktop and other MCP clients</b>: raw <code>mcpServers</code> JSON</summary>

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

To run the PyPI release instead of the Git head, replace `git+https://github.com/BiboyQG/WeChat-MCP` with `wechat-mcp-server`.

</details>

## Tools

Each name links to its signature and return payload. Shared error codes are under [Conventions](docs/detailed-guide.md#conventions). Tools keep WeChat in the background without stealing focus or warping your pointer, briefly handing focus over and restoring your active app only for the few popovers and system file sheets that macOS `WindowServer` hides while inactive. Opening a chat marks it read, as a click would. `list_recent_chats` and `search_chat_messages` never open one.

| Tool | What it does |
| --- | --- |
| [`list_recent_chats`](docs/detailed-guide.md#list_recent_chats) | Lists sidebar chats with unread counts, ISO last-message timestamps, `last_active_on` / `offset` filtering, and previews. Never clicks. |
| [`fetch_messages_by_chat`](docs/detailed-guide.md#fetch_messages_by_chat) | Reads a chat in pages, with timestamps, group sender names, and voice transcripts. |
| [`search_chat_messages`](docs/detailed-guide.md#search_chat_messages) | Searches local history in one chat or all of them, without opening any. |
| [`search_chat_history`](docs/detailed-guide.md#search_chat_history) | Filters a chat's history by date range or category (`files`, `media`, `links`, `music`, `mini_programs`, `channels`). |
| [`get_chat_info`](docs/detailed-guide.md#get_chat_info) | Reads a group's notice and members, or a contact's profile card. |
| [`download_chat_media`](docs/detailed-guide.md#download_chat_media) | Saves a chat or forwarded-bundle image or file to disk. Returns its path, type, and size. |
| [`read_chat_link`](docs/detailed-guide.md#read_chat_link) | Extracts the URL and rendered article text from a rich link card in a chat or forwarded bundle. |
| [`reply_to_messages_by_chat`](docs/detailed-guide.md#reply_to_messages_by_chat) | Sends text, up to 9 local files or images, or a quoted reply. |
| [`forward_message_by_chat`](docs/detailed-guide.md#forward_message_by_chat) | Forwards to 1 to 9 chats. Dry run unless `confirm_forward=true`. |
| [`edit_contact_info`](docs/detailed-guide.md#edit_contact_info) | Sets or clears a contact's remark and description. |
| [`edit_group_chat_info`](docs/detailed-guide.md#edit_group_chat_info) | Sets or clears your private remark for a group and your alias in it. |
| [`read_moments`](docs/detailed-guide.md#read_moments) | Reads the global Moments timeline or a contact's / your own Moments album, with likes and comments. |
| [`interact_moment`](docs/detailed-guide.md#interact_moment) | Likes, unlikes, comments, or replies to a comment on a Moment. Dry run unless `confirm=true`. |
| [`publish_moment`](docs/detailed-guide.md#publish_moment) | Posts text, up to 9 images, or 1 video. `publish=false` stops at a draft. |
| [`add_contact_by_wechat_id`](docs/detailed-guide.md#add_contact_by_wechat_id) | Sends a friend request by WeChat ID or phone number. |

The [plugin](plugins/wechat-mcp/) ships a [`wechat` skill](plugins/wechat-mcp/skills/wechat/SKILL.md) that tells the agent to triage before opening chats, dry-run before forwarding, and ask before sending anything that commits you. Transports, configuration, architecture, and troubleshooting are in the [Detailed Guide](docs/detailed-guide.md). License: [MIT](LICENSE).
