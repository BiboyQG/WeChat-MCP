import { useState } from 'react'
import type { Lang } from '../prefs'
import { server, skill, tools, toolsCopy } from '../content/tools'
import { CodeBlock } from './CodeBlock'
import { Rich } from './Rich'
import { Tabs } from './Tabs'
import './ToolSpec.css'

export function ToolSpec({ lang }: { lang: Lang }) {
  // Opens on the paginated reader, the tool most agents call first.
  const [name, setName] = useState('fetch_messages_by_chat')
  const tool = tools.find(item => item.name === name)!

  return (
    <div className="container page">
      <header className="page-head">
        <h1>{toolsCopy.title[lang]}</h1>
        <p>
          <Rich text={toolsCopy.lede[lang]} />
        </p>
      </header>

      <div className="toolspec surface">
        <Tabs
          idBase="tool"
          label={toolsCopy.tablist[lang]}
          className="tool-list"
          vertical
          items={tools.map(item => ({
            id: item.name,
            label: (
              <>
                <code>{item.name}</code>
                <span className="tool-kind" data-kind={item.kind}>
                  {toolsCopy.kind[item.kind][lang]}
                </span>
              </>
            ),
          }))}
          value={name}
          onChange={setName}
        />

        <div role="tabpanel" id="tool-panel" aria-labelledby={`tool-tab-${name}`} className="tool-detail">
          <p className="tool-summary">
            <Rich text={tool.summary[lang]} />
          </p>

          <CodeBlock label={toolsCopy.signature[lang]} kind="data" code={tool.signature} />

          <h2 className="label">{toolsCopy.parameters[lang]}</h2>
          {tool.params.length === 0 ? (
            <p className="tool-note">{toolsCopy.noParameters[lang]}</p>
          ) : (
            <ul className="params">
              {tool.params.map(param => (
                <li key={param.name}>
                  <div className="param-head">
                    <code className="param-name">{param.name}</code>
                    <code className="param-type">{param.type}</code>
                    {param.fallback === null ? (
                      <span className="param-required">{toolsCopy.required[lang]}</span>
                    ) : (
                      <code className="param-default">= {param.fallback}</code>
                    )}
                  </div>
                  <p>
                    <Rich text={param.note[lang]} />
                  </p>
                </li>
              ))}
            </ul>
          )}
          {tool.note && (
            <p className="tool-note">
              <Rich text={tool.note[lang]} />
            </p>
          )}

          <div className="tool-examples">
            {tool.examples.map(example => (
              <CodeBlock key={example.code} label={example.label[lang]} kind="data" code={example.code} />
            ))}
          </div>
        </div>
      </div>

      <div className="tools-notes">
        <section aria-labelledby="server-heading">
          <h2 id="server-heading">{server.title[lang]}</h2>
          <dl className="server-facts">
            {server.facts.map(fact => (
              <div key={fact.term.en}>
                <dt>{fact.term[lang]}</dt>
                <dd>
                  <Rich text={fact.body[lang]} />
                </dd>
              </div>
            ))}
          </dl>
        </section>

        <section aria-labelledby="skill-heading">
          <h2 id="skill-heading">
            <Rich text={skill.title[lang]} />
          </h2>
          <p>
            <Rich text={skill.body[lang]} />
          </p>
          <ul className="skill-rules">
            {skill.rules.map(rule => (
              <li key={rule.en}>
                <Rich text={rule[lang]} />
              </li>
            ))}
          </ul>
        </section>
      </div>
    </div>
  )
}
