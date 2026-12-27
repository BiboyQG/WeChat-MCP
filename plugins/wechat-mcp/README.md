# WeChat MCP Plugin

Bundles the `wechat-mcp` MCP server (`uvx --from git+https://github.com/BiboyQG/WeChat-MCP wechat-mcp`) together with the `wechat` workflow skill (`skills/wechat/SKILL.md`) for macOS WeChat 4.2+ automation across English & Simplified Chinese UIs and Dark & Light Modes.

## Requirements

- macOS with **WeChat for Mac (`4.2+`, latest stable release)** running and logged in
- [`uv`](https://docs.astral.sh/uv/) (`uvx`) installed on `PATH`
- **System Settings → Privacy & Security → Accessibility** and **Screen & System Audio Recording** enabled for your terminal or agent host app

## Installation

- **Claude Code**: `claude plugin install wechat-mcp --marketplace BiboyQG/WeChat-MCP`
- **Antigravity (`agy`)**: `agy plugin install ./plugins/wechat-mcp`
- **Codex**: `codex mcp add wechat-mcp -- uvx --from git+https://github.com/BiboyQG/WeChat-MCP wechat-mcp` and copy `skills/wechat/SKILL.md` to `~/.agents/skills/wechat/SKILL.md`

See the main repository [README](../../README.md) for an overview and the [Detailed Guide](../../docs/detailed-guide.md) for the full tool reference.
