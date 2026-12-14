import type { L10n } from '../prefs'

type SetupBlock = {
  label: L10n
  kind: 'sh' | 'data'
  code: string
}

export type SetupTab = {
  id: 'claude' | 'codex' | 'agy' | 'json'
  tab: string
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

const registerServer: L10n = { en: '1. Register the MCP server', zh: '1. 注册 MCP 服务器' }

export const setupTabs: SetupTab[] = [
  {
    id: 'claude',
    tab: 'Claude Code',
    blocks: [
      {
        label: { en: 'Plugin: server + `wechat` skill', zh: 'Plugin：服务器 + `wechat` skill' },
        kind: 'sh',
        code: 'claude plugin install wechat-mcp --marketplace BiboyQG/WeChat-MCP',
      },
      {
        label: { en: 'Or the server alone, user scope', zh: '或者只注册服务器，user 范围' },
        kind: 'sh',
        code: 'claude mcp add -s user wechat-mcp -- uvx --from wechat-mcp-server wechat-mcp',
      },
    ],
    note: needsUv,
  },
  {
    id: 'codex',
    tab: 'Codex',
    blocks: [
      {
        label: registerServer,
        kind: 'sh',
        code: 'codex mcp add wechat-mcp -- uvx --from wechat-mcp-server wechat-mcp',
      },
      {
        label: {
          en: '2. Install the skill to `~/.agents/skills/wechat/SKILL.md`',
          zh: '2. 把 skill 装到 `~/.agents/skills/wechat/SKILL.md`',
        },
        kind: 'sh',
        code: installSkill('~/.agents/skills/wechat'),
      },
    ],
    note: needsUv,
  },
  {
    id: 'agy',
    tab: 'Antigravity',
    blocks: [
      {
        label: registerServer,
        kind: 'sh',
        code: 'agy mcp add wechat-mcp -- uvx --from wechat-mcp-server wechat-mcp',
      },
      {
        label: {
          en: '2. Install the skill to `~/.gemini/config/skills/wechat/SKILL.md`',
          zh: '2. 把 skill 装到 `~/.gemini/config/skills/wechat/SKILL.md`',
        },
        kind: 'sh',
        code: installSkill('~/.gemini/config/skills/wechat'),
      },
      {
        label: {
          en: 'Or both, inside a local clone',
          zh: '或者在本地克隆的仓库里一步完成',
        },
        kind: 'sh',
        code: 'agy plugin install ./plugins/wechat-mcp',
      },
    ],
    note: needsUv,
  },
  {
    id: 'json',
    tab: 'MCP JSON',
    blocks: [
      {
        label: {
          en: '`mcpServers` entry for Claude Desktop or any client that reads one',
          zh: '`mcpServers` 配置项，用于 Claude Desktop 或其他读取它的客户端',
        },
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

// The same setup done by the agent itself: one prompt, copied from a bar under the tabs.
export const agentSetup = {
  title: { en: 'Let your agent set itself up', zh: '让 Agent 自动完成配置' },
  copy: { en: 'Copy setup prompt', zh: '复制配置指令' },
  toggle: { en: 'View prompt', zh: '查看指令' },
  label: {
    en: 'Paste into Claude Code, Codex or Antigravity',
    zh: '粘贴给 Claude Code、Codex 或 Antigravity',
  },
  prompt: agentPrompt,
  note: {
    en: 'The agent pre-warms `uvx`, checks `AXIsProcessTrusted` and `CGPreflightScreenCaptureAccess`, registers `wechat-mcp`, and installs the bundled `wechat` skill for whichever of the three it is running in. The prompt follows README.md, whose commands use `uvx --from git+https://github.com/BiboyQG/WeChat-MCP wechat-mcp` and build from `master`; `uvx --from wechat-mcp-server wechat-mcp` runs the latest release on PyPI.',
    zh: 'Agent 会预热 `uvx`，检查 `AXIsProcessTrusted` 和 `CGPreflightScreenCaptureAccess` 两项权限，注册 `wechat-mcp`，并按它所在的环境安装内置的 `wechat` skill。指令按 README.md 执行，其中的命令用 `uvx --from git+https://github.com/BiboyQG/WeChat-MCP wechat-mcp`，从 `master` 构建；`uvx --from wechat-mcp-server wechat-mcp` 运行的是 PyPI 上的最新发布版。',
  },
} satisfies Record<string, L10n>

export const setupLabels = {
  heading: { en: 'Quick setup', zh: '快速接入' },
  tablist: { en: 'Setup method', zh: '接入方式' },
  copy: { en: 'Copy', zh: '复制' },
  copied: { en: 'Copied', zh: '已复制' },
} satisfies Record<string, L10n>
