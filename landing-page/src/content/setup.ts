import type { L10n } from '../prefs'

type SetupBlock = {
  label: L10n
  kind: 'prompt' | 'sh' | 'data'
  code: L10n | string
}

export type SetupTab = {
  id: 'agent' | 'claude' | 'codex' | 'agy' | 'json'
  tab: L10n
  badge?: L10n
  lead: L10n
  blocks: SetupBlock[]
  note: L10n
}

// Both prompts are copied verbatim from README.md and docs/README_zh.md.
const agentPrompt: L10n = {
  en: `Set up WeChat-MCP (https://github.com/BiboyQG/WeChat-MCP) for my current coding agent on macOS by following https://raw.githubusercontent.com/BiboyQG/WeChat-MCP/master/README.md:
1. Ensure \`uv\` (\`uvx\`) is installed, then pre-warm the runtime and check macOS permissions by running:
   uvx --from git+https://github.com/BiboyQG/WeChat-MCP python -c "import Quartz, ApplicationServices as AS; print('Accessibility:', bool(AS.AXIsProcessTrusted()), 'ScreenRecording:', bool(Quartz.CGPreflightScreenCaptureAccess()))"
2. Detect which coding agent environment you are running in (Claude Code, Codex, or Antigravity) and run the matching setup commands from README.md to install both the \`wechat-mcp\` MCP server and the \`wechat\` skill (\`plugins/wechat-mcp/skills/wechat/SKILL.md\`).
3. Report what you configured, whether Accessibility or Screen Recording still needs to be enabled in System Settings -> Privacy & Security, and whether I need to reload/restart this session to activate the MCP tools.`,
  zh: `请参考 https://raw.githubusercontent.com/BiboyQG/WeChat-MCP/master/README.md 为我当前的 macOS coding agent 配置 WeChat-MCP（https://github.com/BiboyQG/WeChat-MCP）：
1. 确认本机已安装 \`uv\`（\`uvx\`），运行以下命令预热运行环境并检查 macOS 权限：
   uvx --from git+https://github.com/BiboyQG/WeChat-MCP python -c "import Quartz, ApplicationServices as AS; print('Accessibility:', bool(AS.AXIsProcessTrusted()), 'ScreenRecording:', bool(Quartz.CGPreflightScreenCaptureAccess()))"
2. 自动识别你当前所在的 Agent 环境（Claude Code、Codex 或 Antigravity），按 README.md 中对应命令全局配置 \`wechat-mcp\` MCP Server 并安装内置的 \`wechat\` skill（\`plugins/wechat-mcp/skills/wechat/SKILL.md\`）。
3. 告诉我已完成的配置项、是否还需要在「系统设置 -> 隐私与安全性」中开启辅助功能或录屏权限，以及是否需要重启/刷新当前会话来激活 MCP 工具。`,
}

const SKILL_URL =
  'https://raw.githubusercontent.com/BiboyQG/WeChat-MCP/master/plugins/wechat-mcp/skills/wechat/SKILL.md'

const installSkill = (dir: string) =>
  `mkdir -p ${dir} && curl -fsSL \\\n  ${SKILL_URL} \\\n  -o ${dir}/SKILL.md`

const needsUv: L10n = {
  en: 'Needs `uv` on your `PATH`: `curl -LsSf https://astral.sh/uv/install.sh | sh`',
  zh: '需要先装好 `uv`：`curl -LsSf https://astral.sh/uv/install.sh | sh`',
}

const registerServer: L10n = { en: 'Register the MCP server', zh: '注册 MCP 服务器' }

export const setupTabs: SetupTab[] = [
  {
    id: 'agent',
    tab: { en: 'Paste to Agent', zh: '复制给 Agent' },
    badge: { en: 'recommended', zh: '推荐' },
    lead: {
      en: 'Paste this into Claude Code, Codex or Antigravity. The agent pre-warms `uvx`, checks `AXIsProcessTrusted` and `CGPreflightScreenCaptureAccess`, registers `wechat-mcp`, and installs the bundled `wechat` skill for whichever of the three it is running in.',
      zh: '把这段话粘贴给 Claude Code、Codex 或 Antigravity。Agent 会预热 `uvx`，检查 `AXIsProcessTrusted` 和 `CGPreflightScreenCaptureAccess` 两项权限，注册 `wechat-mcp`，并按它所在的环境安装内置的 `wechat` skill。',
    },
    blocks: [{ label: { en: 'Prompt', zh: '提示词' }, kind: 'prompt', code: agentPrompt }],
    note: {
      en: '0.3.0 is on PyPI as `wechat-mcp-server`, and `uvx --from wechat-mcp-server wechat-mcp` runs that release. The prompt follows README.md, whose commands use `uvx --from git+https://github.com/BiboyQG/WeChat-MCP wechat-mcp` and build from `master`.',
      zh: '0.3.0 已发布到 PyPI，包名 `wechat-mcp-server`，`uvx --from wechat-mcp-server wechat-mcp` 运行的就是这个发布版。提示词按 README.md 执行，其中的命令用 `uvx --from git+https://github.com/BiboyQG/WeChat-MCP wechat-mcp`，从 `master` 构建。',
    },
  },
  {
    id: 'claude',
    tab: { en: 'Claude Code', zh: 'Claude Code' },
    lead: {
      en: 'The plugin registers the MCP server and installs the `wechat` skill in one step. Use the second command if you only want the server.',
      zh: 'Plugin 一步完成 MCP 服务器注册和 `wechat` skill 安装。只想要服务器的话用第二条。',
    },
    blocks: [
      {
        label: { en: 'Plugin: MCP server + `wechat` skill', zh: 'Plugin：MCP 服务器 + `wechat` skill' },
        kind: 'sh',
        code: 'claude plugin install wechat-mcp --marketplace BiboyQG/WeChat-MCP',
      },
      {
        label: { en: 'MCP server only, user scope', zh: '只注册 MCP 服务器，user 范围' },
        kind: 'sh',
        code: 'claude mcp add -s user wechat-mcp -- uvx --from wechat-mcp-server wechat-mcp',
      },
    ],
    note: needsUv,
  },
  {
    id: 'codex',
    tab: { en: 'Codex', zh: 'Codex' },
    lead: {
      en: 'Codex takes the server and the skill as two separate steps.',
      zh: 'Codex 需要分两步：注册服务器，再安装 skill。',
    },
    blocks: [
      {
        label: registerServer,
        kind: 'sh',
        code: 'codex mcp add wechat-mcp -- uvx --from wechat-mcp-server wechat-mcp',
      },
      {
        label: {
          en: 'Install the skill to `~/.agents/skills/wechat/SKILL.md`',
          zh: '把 skill 装到 `~/.agents/skills/wechat/SKILL.md`',
        },
        kind: 'sh',
        code: installSkill('~/.agents/skills/wechat'),
      },
    ],
    note: needsUv,
  },
  {
    id: 'agy',
    tab: { en: 'Antigravity', zh: 'Antigravity' },
    lead: {
      en: 'The same two steps with `agy`. From a local clone of the repository, `agy plugin install` does both at once.',
      zh: '用 `agy` 走同样的两步。如果已经把仓库克隆到本地，`agy plugin install` 可以一步完成。',
    },
    blocks: [
      {
        label: registerServer,
        kind: 'sh',
        code: 'agy mcp add wechat-mcp -- uvx --from wechat-mcp-server wechat-mcp',
      },
      {
        label: {
          en: 'Install the skill to `~/.gemini/config/skills/wechat/SKILL.md`',
          zh: '把 skill 装到 `~/.gemini/config/skills/wechat/SKILL.md`',
        },
        kind: 'sh',
        code: installSkill('~/.gemini/config/skills/wechat'),
      },
      {
        label: {
          en: 'Or, inside a local clone: server + skill',
          zh: '或者在本地克隆的仓库里：服务器 + skill',
        },
        kind: 'sh',
        code: 'agy plugin install ./plugins/wechat-mcp',
      },
    ],
    note: needsUv,
  },
  {
    id: 'json',
    tab: { en: 'MCP JSON', zh: 'MCP JSON' },
    lead: {
      en: 'For Claude Desktop, or any MCP client that reads an `mcpServers` block.',
      zh: '用于 Claude Desktop，或任何读取 `mcpServers` 配置的 MCP 客户端。',
    },
    blocks: [
      {
        label: { en: '`mcpServers` entry', zh: '`mcpServers` 配置项' },
        kind: 'data',
        code: `{
  "mcpServers": {
    "wechat-mcp": {
      "command": "uvx",
      "args": ["--from", "wechat-mcp-server", "wechat-mcp"]
    }
  }
}`,
      },
    ],
    note: {
      en: 'To run from `master` instead of the PyPI release, replace `"wechat-mcp-server"` with `"git+https://github.com/BiboyQG/WeChat-MCP"`.',
      zh: '想跑 `master` 而不是 PyPI 发布版，把 `"wechat-mcp-server"` 换成 `"git+https://github.com/BiboyQG/WeChat-MCP"`。',
    },
  },
]

export const setupLabels = {
  heading: { en: 'Quick setup', zh: '快速接入' },
  tablist: { en: 'Setup method', zh: '接入方式' },
  copy: { en: 'Copy', zh: '复制' },
  copied: { en: 'Copied', zh: '已复制' },
} satisfies Record<string, L10n>
