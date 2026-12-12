import type { Lang } from '../prefs'
import { setupLabels } from '../content/setup'
import { requirements } from '../content/site'
import { CodeBlock } from './CodeBlock'
import { CheckIcon } from './Icons'
import { Rich } from './Rich'
import './Requirements.css'

export function Requirements({ lang }: { lang: Lang }) {
  const { permissions, environments } = requirements

  return (
    <section className="section" aria-labelledby="requirements-heading">
      <div className="container">
        <header className="section-head">
          <h2 id="requirements-heading">{requirements.title[lang]}</h2>
          <p>{requirements.lede[lang]}</p>
        </header>

        <div className="req-grid">
          <article className="req-card surface">
            <h3>{permissions.title[lang]}</h3>
            <p className="req-text">{permissions.intro[lang]}</p>
            <ul className="req-perms">
              {permissions.items.map(item => (
                <li key={item.check}>
                  <CheckIcon size={16} />
                  <div>
                    <p className="req-perm-name">
                      <strong>{item.name[lang]}</strong>
                      <code>{item.check}</code>
                    </p>
                    <p className="req-text">
                      <Rich text={item.body[lang]} />
                    </p>
                  </div>
                </li>
              ))}
            </ul>
            <p className="req-text">{permissions.outro[lang]}</p>
            <CodeBlock
              label={permissions.checkLabel[lang]}
              kind="sh"
              code={permissions.checkCommand}
              copy={{ idle: setupLabels.copy[lang], done: setupLabels.copied[lang] }}
            />
          </article>

          <article className="req-card surface">
            <h3>{environments.title[lang]}</h3>
            <table className="req-matrix">
              <caption className="label">{environments.matrixCaption[lang]}</caption>
              <thead>
                <tr>
                  <td />
                  {environments.columns.map(column => (
                    <th key={column.en} scope="col">
                      {column[lang]}
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {environments.rows.map(row => (
                  <tr key={row.en}>
                    <th scope="row">{row[lang]}</th>
                    {environments.columns.map(column => (
                      <td key={column.en}>
                        <CheckIcon size={16} />
                        <span className="sr-only">{environments.supported[lang]}</span>
                      </td>
                    ))}
                  </tr>
                ))}
              </tbody>
            </table>
            <ul className="req-list">
              {environments.items.map(item => (
                <li key={item.en}>
                  <CheckIcon size={16} />
                  <span>
                    <Rich text={item[lang]} />
                  </span>
                </li>
              ))}
            </ul>
            <p className="req-unsupported">{environments.unsupported[lang]}</p>
          </article>
        </div>
      </div>
    </section>
  )
}
