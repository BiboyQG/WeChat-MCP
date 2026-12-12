import type { Lang } from '../prefs'
import { changelogCopy, releases } from '../content/changelog'
import { setupLabels } from '../content/setup'
import { links } from '../content/site'
import { CodeBlock } from './CodeBlock'
import { ArrowUpRight } from './Icons'
import { Rich } from './Rich'
import './Changelog.css'

export function Changelog({ lang }: { lang: Lang }) {
  const copy = { idle: setupLabels.copy[lang], done: setupLabels.copied[lang] }

  return (
    <div className="container changelog">
      <header className="changelog-head">
        <h1>{changelogCopy.title[lang]}</h1>
        <p>
          <Rich text={changelogCopy.lede[lang]} />
        </p>
      </header>

      {releases.map((release, index) => (
        <article key={release.version} className="release" aria-labelledby={`release-${release.version}`}>
          <div className="release-meta">
            <h2 id={`release-${release.version}`}>v{release.version}</h2>
            {index === 0 && (
              <span className="release-latest">
                <span className="version-dot" aria-hidden="true" />
                {changelogCopy.latest[lang]}
              </span>
            )}
            <time dateTime={release.date}>{release.date}</time>
            <a href={`${links.github}/releases/tag/v${release.version}`} target="_blank" rel="noreferrer">
              {changelogCopy.githubRelease[lang]}
              <ArrowUpRight />
            </a>
            <a href={`${links.pypi}${release.version}/`} target="_blank" rel="noreferrer">
              PyPI
              <ArrowUpRight />
            </a>
          </div>

          <div className="release-body">
            <h3 className="release-title">{release.title[lang]}</h3>
            <p className="release-summary">
              <Rich text={release.summary[lang]} />
            </p>
            {release.install && (
              <CodeBlock label={changelogCopy.install[lang]} kind="sh" code={release.install} copy={copy} />
            )}

            {release.groups.map(group => (
              <section key={group.heading.en} className="release-group">
                <h4>{group.heading[lang]}</h4>
                <ul>
                  {group.items.map(item => (
                    <li key={item.en}>
                      <Rich text={item[lang]} />
                    </li>
                  ))}
                </ul>
              </section>
            ))}
          </div>
        </article>
      ))}
    </div>
  )
}
