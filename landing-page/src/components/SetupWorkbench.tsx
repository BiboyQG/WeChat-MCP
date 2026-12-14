import { useState } from 'react'
import type { Lang } from '../prefs'
import { agentSetup, setupLabels, setupTabs } from '../content/setup'
import type { SetupTab } from '../content/setup'
import { CodeBlock, CopyButton } from './CodeBlock'
import { ChevronDown } from './Icons'
import { Rich } from './Rich'
import { Tabs } from './Tabs'
import './SetupWorkbench.css'

export function SetupWorkbench({ lang }: { lang: Lang }) {
  const [tabId, setTabId] = useState<SetupTab['id']>('claude')
  const [promptOpen, setPromptOpen] = useState(false)
  const tab = setupTabs.find(item => item.id === tabId)!
  const prompt = agentSetup.prompt[lang]

  return (
    <section className="setup surface" aria-labelledby="setup-heading">
      <h2 id="setup-heading" className="sr-only">
        {setupLabels.heading[lang]}
      </h2>
      <Tabs
        idBase="setup"
        label={setupLabels.tablist[lang]}
        className="setup-tabs"
        items={setupTabs.map(item => ({ id: item.id, label: item.tab }))}
        value={tabId}
        onChange={setTabId}
      />
      <div role="tabpanel" id="setup-panel" aria-labelledby={`setup-tab-${tabId}`} className="setup-panel">
        {tab.blocks.map(block => (
          // Keyed by content so the "Copied" state never carries over to another command.
          <CodeBlock
            key={block.code}
            label={<Rich text={block.label[lang]} />}
            kind={block.kind}
            code={block.code}
            copy={{ idle: setupLabels.copy[lang], done: setupLabels.copied[lang] }}
          />
        ))}
        <p className="setup-note">
          <Rich text={tab.note[lang]} />
        </p>
      </div>

      <div className="setup-agent" data-open={promptOpen || undefined}>
        <div className="setup-agent-bar">
          <h3>{agentSetup.title[lang]}</h3>
          <div className="setup-agent-actions">
            <CopyButton key={prompt} text={prompt} idle={agentSetup.copy[lang]} done={setupLabels.copied[lang]} />
            <button
              type="button"
              className="setup-agent-toggle"
              aria-expanded={promptOpen}
              aria-controls="setup-agent-prompt"
              onClick={() => setPromptOpen(open => !open)}
            >
              {agentSetup.toggle[lang]}
              <ChevronDown />
            </button>
          </div>
        </div>
        {/* inert keeps the collapsed prompt out of the accessibility tree while it stays
            in the DOM for the height transition. */}
        <div id="setup-agent-prompt" className="setup-agent-panel" inert={!promptOpen}>
          <div>
            <div className="setup-agent-body">
              <CodeBlock label={agentSetup.label[lang]} kind="prompt" code={prompt} />
              <p className="setup-note">
                <Rich text={agentSetup.note[lang]} />
              </p>
            </div>
          </div>
        </div>
      </div>
    </section>
  )
}
