import { useState } from 'react'
import type { Lang } from '../prefs'
import { annotations, skill, tools, toolsCopy } from '../content/tools'
import { CodeBlock } from './CodeBlock'
import { Rich } from './Rich'
import { Tabs } from './Tabs'
import './ToolSpec.css'

export function ToolSpec({ lang }: { lang: Lang }) {
  // Opens on the paginated reader, the tool most agents call first.
  const [name, setName] = useState('fetch_messages_by_chat')
  const tool = tools.find(item => item.name === name)!

  return (
    <section className="section" aria-labelledby="tools-heading">
      <div className="container">
        <header className="section-head">
          <h2 id="tools-heading">{toolsCopy.title[lang]}</h2>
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
            <div className="tool-hints">
              <span className="tool-kind" data-kind={tool.kind}>
                {toolsCopy.kind[tool.kind][lang]}
              </span>
              <div className="tokens">
                {(tool.annotation ?? annotations[tool.kind]).map(hint => (
                  <code key={hint}>{hint}</code>
                ))}
              </div>
            </div>

            <h3 className="label">{toolsCopy.parameters[lang]}</h3>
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

        <dl className="server-facts">
          {toolsCopy.server.map(fact => (
            <div key={fact.term.en}>
              <dt>{fact.term[lang]}</dt>
              <dd>
                <Rich text={fact.body[lang]} />
              </dd>
            </div>
          ))}
        </dl>

        <div className="skill">
          <div className="skill-intro">
            <h3>
              <Rich text={skill.title[lang]} />
            </h3>
            <p>
              <Rich text={skill.body[lang]} />
            </p>
            <CodeBlock label={skill.treeLabel[lang]} kind="plain" code={skill.tree} />
          </div>
          <dl className="skill-rules">
            {skill.rules.map(rule => (
              <div key={rule.term.en}>
                <dt>{rule.term[lang]}</dt>
                <dd>
                  <Rich text={rule.body[lang]} />
                </dd>
              </div>
            ))}
          </dl>
        </div>
      </div>
    </section>
  )
}
