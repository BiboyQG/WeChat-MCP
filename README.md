<div align="center">

# WeChat MCP

A local MCP server for WeChat on macOS.<br>
It reads the window with Apple Vision OCR and acts through synthetic input.

[Website](https://banghaochi.com/WeChat-MCP/) | [PyPI](https://pypi.org/project/wechat-mcp-server/) | [Detailed Guide](docs/detailed-guide.md) | English | [中文](docs/README_zh.md)

</div>

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/architecture-dark.svg">
    <img alt="How WeChat MCP works: it captures the WeChat window, segments panes and message bubbles, reads them with Apple Vision OCR, and returns JSON to the agent. Tool calls act on the window through CGEvent input and NSPasteboard." src="docs/assets/architecture-light.svg" width="100%">
  </picture>
</p>

WeChat 4.x for Mac hides its accessibility tree, so an agent has no widget hierarchy to query. WeChat MCP works from the window instead. It captures the WeChat window by `CGWindowID`, segments the panes and message bubbles in 2D, reads them with Apple Vision OCR, and acts through `CGEvent` input and `NSPasteboard`. The server runs locally on your Mac.

With it, an agent can work with text, voice notes, images, and files in WeChat. It can triage unread chats without opening them, read and search history, download attachments, reply, and forward. Forwarding is a dry run by default.

## Quick setup

You need:

- macOS with WeChat for Mac `4.x+`, running and signed in. The UI can be English or 简体中文, in Light or Dark Mode.
- [`uv`](https://docs.astral.sh/uv/), which supplies Python 3.12+.
- **Accessibility** and **Screen & System Audio Recording** permission for your terminal or MCP host app, under System Settings > Privacy & Security. The guide covers [checking both](docs/detailed-guide.md#permissions) and [troubleshooting](docs/detailed-guide.md#troubleshooting).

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

Or run the commands for your agent, then restart its session so the tools load.

### Claude Code

```bash
# Plugin: registers the wechat-mcp server and the wechat skill
claude plugin install wechat-mcp --marketplace BiboyQG/WeChat-MCP

# Or the MCP server alone, at user scope
claude mcp add -s user wechat-mcp -- uvx --from git+https://github.com/BiboyQG/WeChat-MCP wechat-mcp
```

### Codex

```bash
# MCP server, then the wechat skill
codex mcp add wechat-mcp -- uvx --from git+https://github.com/BiboyQG/WeChat-MCP wechat-mcp
mkdir -p ~/.agents/skills/wechat && curl -fsSL https://raw.githubusercontent.com/BiboyQG/WeChat-MCP/master/plugins/wechat-mcp/skills/wechat/SKILL.md -o ~/.agents/skills/wechat/SKILL.md
```

### Antigravity

```bash
# MCP server, then the wechat skill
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
      "args": [
        "--from",
        "git+https://github.com/BiboyQG/WeChat-MCP",
        "wechat-mcp"
      ]
    }
  }
}
```

To run the PyPI release instead of the Git head, replace `git+https://github.com/BiboyQG/WeChat-MCP` with `wechat-mcp-server`.

</details>

## Tools

Eleven tools: four read, one saves chat attachments to disk, and six send or edit. A tool that opens a chat marks it read, just as clicking it would. `list_recent_chats` and `search_chat_messages` never open one. Each name links to its signature, parameters, return payload, and error codes in the [Detailed Guide](docs/detailed-guide.md#tools).

| Tool | What it does |
| --- | --- |
| [`list_recent_chats`](docs/detailed-guide.md#list_recent_chats) | Lists the open chat and sidebar sessions with unread counts, mention and draft flags, times, and previews. It never clicks, so unread badges stay. |
| [`fetch_messages_by_chat`](docs/detailed-guide.md#fetch_messages_by_chat) | Opens a chat and reads it oldest to newest with `limit` / `offset` paging. Names group senders, expands forwarded `Chat History` bundles, and transcribes voice notes without playing them. |
| [`search_chat_messages`](docs/detailed-guide.md#search_chat_messages) | Searches local chat history across all chats or inside one, without switching the open chat or clearing unread badges. |
| [`get_chat_info`](docs/detailed-guide.md#get_chat_info) | Reads group details (member count, notice, members, remark, your alias) or contact details (WeChat ID, nickname, remark, tags, region). |
| [`download_chat_media`](docs/detailed-guide.md#download_chat_media) | Saves an image or file attachment from a chat to disk and returns its path, MIME type, and size. |
| [`reply_to_messages_by_chat`](docs/detailed-guide.md#reply_to_messages_by_chat) | Sends one or several text bubbles, up to 9 local files or images, or a reply that quotes an earlier message. |
| [`forward_message_by_chat`](docs/detailed-guide.md#forward_message_by_chat) | Forwards a text, image, video, file, or card to 1 to 9 chats. By default it selects the recipients, cancels, and reports what it would send. It sends only with `confirm_forward=true`. |
| [`edit_contact_info`](docs/detailed-guide.md#edit_contact_info) | Sets or clears a contact's remark and description. |
| [`edit_group_chat_info`](docs/detailed-guide.md#edit_group_chat_info) | Sets or clears your private remark for a group and your alias in it. |
| [`publish_moment`](docs/detailed-guide.md#publish_moment) | Posts a Moment with text, up to 9 ordered images, or one video. `publish=false` leaves a draft open for review. |
| [`add_contact_by_wechat_id`](docs/detailed-guide.md#add_contact_by_wechat_id) | Finds a user by WeChat ID or phone number and sends a friend request with a greeting, remark, and privacy options. |

## Plugin and skill

[`plugins/wechat-mcp`](plugins/wechat-mcp/) bundles the server definition with a [`wechat` skill](plugins/wechat-mcp/skills/wechat/SKILL.md) for Claude Code, Codex, and Antigravity. The skill gives the agent a working order: triage before opening chats, page with `offset` instead of refetching, dry-run before forwarding, and ask before sending anything that commits you.

## Documentation

- [Detailed Guide](docs/detailed-guide.md): tool reference, HTTP and SSE transports, environment variables, architecture, development, and troubleshooting
- [Plugin README](plugins/wechat-mcp/README.md): what the bundle contains and how each agent installs it

## License

MIT. See [LICENSE](LICENSE).
