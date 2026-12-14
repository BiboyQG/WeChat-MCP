import { useState } from 'react'
import type { Lang } from '../prefs'
import { changelogCopy, releases } from '../content/changelog'
import type { Release } from '../content/changelog'
import { setupLabels } from '../content/setup'
import { links } from '../content/site'
import { CodeBlock } from './CodeBlock'
import { ArrowUpRight, ChevronDown } from './Icons'
import { Rich } from './Rich'
import './Changelog.css'

type EntryProps = { lang: Lang; release: Release; latest: boolean; startOpen: boolean }

// One release: a row with its version, date and title that opens and closes the notes.
function ReleaseEntry({ lang, release, latest, startOpen }: EntryProps) {
  const [open, setOpen] = useState(startOpen)
  const id = `release-${release.version}`

  return (
    <article id={id} className="release" data-open={open || undefined}>
      <h2>
        <button
          type="button"
          id={`${id}-toggle`}
          className="release-toggle"
          aria-expanded={open}
          aria-controls={`${id}-notes`}
          onClick={() => setOpen(value => !value)}
        >
          <span className="release-id">
            <span className="release-version">v{release.version}</span>{' '}
            {latest && (
              <span className="release-latest">
                <span className="version-dot" aria-hidden="true" />
                {changelogCopy.latest[lang]}
              </span>
            )}{' '}
            <time dateTime={release.date}>{release.date}</time>
          </span>{' '}
          <span className="release-title">{release.title[lang]}</span>
          <ChevronDown />
        </button>
      </h2>

      {/* inert keeps the collapsed notes out of the tab order and the accessibility tree
          while they stay in the DOM for the height transition. */}
      <div id={`${id}-notes`} role="region" aria-labelledby={`${id}-toggle`} className="release-panel" inert={!open}>
        <div>
          <div className="release-notes">
            <div className="release-links">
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
              <p className="release-summary">
                <Rich text={release.summary[lang]} />
              </p>
              {release.install && (
                <CodeBlock
                  label={changelogCopy.install[lang]}
                  kind="sh"
                  code={release.install}
                  copy={{ idle: setupLabels.copy[lang], done: setupLabels.copied[lang] }}
                />
              )}

              {release.groups.map(group => (
                <section key={group.heading.en} className="release-group">
                  <h3>{group.heading[lang]}</h3>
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
          </div>
        </div>
      </div>
    </article>
  )
}

// `linked` is the version named by a '#release-…' link; it starts open next to the latest.
export function Changelog({ lang, linked }: { lang: Lang; linked?: string }) {
  return (
    <div className="container page">
      <header className="page-head">
        <h1>{changelogCopy.title[lang]}</h1>
        <p>
          <Rich text={changelogCopy.lede[lang]} />
        </p>
      </header>

      {releases.map((release, index) => (
        <ReleaseEntry
          key={release.version}
          lang={lang}
          release={release}
          latest={index === 0}
          startOpen={index === 0 || release.version === linked}
        />
      ))}
    </div>
  )
}
