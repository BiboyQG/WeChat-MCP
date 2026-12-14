import type { Lang } from '../prefs'
import { links, requirements } from '../content/site'
import { ArrowUpRight, CheckIcon } from './Icons'
import { Rich } from './Rich'
import './Requirements.css'

export function Requirements({ lang }: { lang: Lang }) {
  const { permissions, setups } = requirements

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
            <ul className="req-list">
              {permissions.items.map(item => (
                <li key={item.name.en}>
                  <CheckIcon size={16} />
                  <div>
                    <strong>{item.name[lang]}</strong>
                    <p>{item.body[lang]}</p>
                  </div>
                </li>
              ))}
            </ul>
            <p className="req-text">
              {permissions.outro[lang]}{' '}
              <a href={`${links.guide}#permissions`} target="_blank" rel="noreferrer">
                {permissions.check[lang]}
                <ArrowUpRight />
              </a>
            </p>
          </article>

          <article className="req-card surface">
            <h3>{setups.title[lang]}</h3>
            <ul className="req-list">
              {setups.items.map(item => (
                <li key={item.en}>
                  <CheckIcon size={16} />
                  <span>
                    <Rich text={item[lang]} />
                  </span>
                </li>
              ))}
            </ul>
          </article>
        </div>
      </div>
    </section>
  )
}
