import { useState } from 'react'
import type { Lang } from '../prefs'
import { setupLabels, setupTabs } from '../content/setup'
import type { SetupTab } from '../content/setup'
import { CodeBlock } from './CodeBlock'
import { Rich } from './Rich'
import { Tabs } from './Tabs'
import './SetupWorkbench.css'

export function SetupWorkbench({ lang }: { lang: Lang }) {
  const [tabId, setTabId] = useState<SetupTab['id']>('agent')
  const tab = setupTabs.find(item => item.id === tabId)!
  const copy = { idle: setupLabels.copy[lang], done: setupLabels.copied[lang] }

  return (
    <section className="setup surface" aria-labelledby="setup-heading">
      <h2 id="setup-heading" className="sr-only">
        {setupLabels.heading[lang]}
      </h2>
      <Tabs
        idBase="setup"
        label={setupLabels.tablist[lang]}
        className="setup-tabs"
        items={setupTabs.map(item => ({
          id: item.id,
          label: (
            <>
              {item.tab[lang]}
              {item.badge && <span className="setup-badge">{item.badge[lang]}</span>}
            </>
          ),
        }))}
        value={tabId}
        onChange={setTabId}
      />
      <div role="tabpanel" id="setup-panel" aria-labelledby={`setup-tab-${tabId}`} className="setup-panel">
        <p className="setup-lead">
          <Rich text={tab.lead[lang]} />
        </p>
        {tab.blocks.map(block => {
          const code = typeof block.code === 'string' ? block.code : block.code[lang]
          return (
            // Keyed by content so the "Copied" state never carries over to another command.
            <CodeBlock
              key={code}
              label={<Rich text={block.label[lang]} />}
              kind={block.kind}
              code={code}
              copy={copy}
            />
          )
        })}
        <p className="setup-note">
          <Rich text={tab.note[lang]} />
        </p>
      </div>
    </section>
  )
}
