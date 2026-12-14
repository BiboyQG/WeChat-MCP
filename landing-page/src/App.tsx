import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { flushSync } from 'react-dom'
import { initialLang, initialTheme, savePref } from './prefs'
import type { Lang, Theme } from './prefs'
import { VERSION, hero, links, nav, pageTitle, specs } from './content/site'
import { Changelog } from './components/Changelog'
import { Faq } from './components/Faq'
import { ArrowRight, ArrowUpRight, BrandMark, GitHubIcon, MoonIcon, SunIcon } from './components/Icons'
import { Requirements } from './components/Requirements'
import { Rich } from './components/Rich'
import { SetupWorkbench } from './components/SetupWorkbench'
import { ToolSpec } from './components/ToolSpec'
import { Walkthrough } from './components/Walkthrough'
import './App.css'

type View = 'overview' | 'tools' | 'changelog'

// '#release-0.3.1' is the changelog with that release open.
function routeFromHash(): { view: View; release?: string } {
  const { hash } = window.location
  if (hash === '#tools') return { view: 'tools' }
  if (hash === '#changelog') return { view: 'changelog' }
  if (hash.startsWith('#release-')) return { view: 'changelog', release: hash.slice('#release-'.length) }
  return { view: 'overview' }
}

const releaseElement = (version?: string) => (version ? document.getElementById(`release-${version}`) : null)

function App() {
  const [lang, setLang] = useState<Lang>(initialLang)
  const [theme, setTheme] = useState<Theme>(initialTheme)
  const [{ view, release }, setRoute] = useState(routeFromHash)
  const main = useRef<HTMLElement>(null)
  const otherLang: Lang = lang === 'en' ? 'zh' : 'en'
  const otherTheme: Theme = theme === 'light' ? 'dark' : 'light'
  const themeLabel = (otherTheme === 'dark' ? nav.toDark : nav.toLight)[lang]

  useEffect(() => {
    // On load the browser looks for the fragment's element before React has rendered it.
    releaseElement(routeFromHash().release)?.scrollIntoView()

    const onHashChange = () => {
      const next = routeFromHash()
      // Render the new view first: the link that was clicked may have been unmounted with the
      // old one, which would leave keyboard focus on <body>.
      flushSync(() => setRoute(next))
      main.current?.focus({ preventScroll: true })
      // A release link lands on that release; every other view opens at the top.
      const target = releaseElement(next.release)
      if (target) target.scrollIntoView()
      else window.scrollTo(0, 0)
    }
    window.addEventListener('hashchange', onHashChange)
    return () => window.removeEventListener('hashchange', onHashChange)
  }, [])

  // Before paint: the :lang(zh) type rules depend on it.
  useLayoutEffect(() => {
    document.documentElement.lang = lang === 'zh' ? 'zh-CN' : 'en'
    document.title = view === 'overview' ? pageTitle[lang] : `WeChat MCP ${nav[view][lang]}`
  }, [lang, view])

  const switchLang = () => {
    setLang(otherLang)
    savePref('lang', otherLang)
  }

  // A link to the view already in the URL fires no hashchange, so it would not scroll.
  const toTop = () => window.scrollTo(0, 0)

  const switchTheme = () => {
    setTheme(otherTheme)
    document.documentElement.dataset.theme = otherTheme
    savePref('theme', otherTheme)
  }

  return (
    <>
      <header className="nav">
        <div className="container nav-inner">
          <a className="brand" href="#overview" onClick={toTop}>
            <BrandMark />
            <span className="brand-name">WeChat MCP</span>
            <span className="version-pill">
              <span className="version-dot" aria-hidden="true" />v{VERSION}
            </span>
          </a>

          <nav className="nav-views" aria-label={nav.views[lang]}>
            {(['overview', 'tools', 'changelog'] as const).map(item => (
              <a key={item} href={`#${item}`} aria-current={view === item ? 'page' : undefined} onClick={toTop}>
                {nav[item][lang]}
              </a>
            ))}
          </nav>

          {/* Each button shows what a click switches to. */}
          <div className="nav-controls">
            <button
              type="button"
              className="nav-toggle"
              lang={otherLang === 'zh' ? 'zh-CN' : 'en'}
              aria-label={nav.toOtherLanguage[lang]}
              onClick={switchLang}
            >
              {otherLang === 'zh' ? '中文' : 'EN'}
            </button>
            <button
              type="button"
              className="nav-toggle nav-toggle-icon"
              aria-label={themeLabel}
              title={themeLabel}
              onClick={switchTheme}
            >
              {otherTheme === 'dark' ? <MoonIcon /> : <SunIcon />}
            </button>
          </div>

          <div className="nav-links">
            <a href={links.github} target="_blank" rel="noreferrer">
              <GitHubIcon />
              <span>GitHub</span>
            </a>
            <a href={links.pypi} target="_blank" rel="noreferrer">
              PyPI
              <ArrowUpRight />
            </a>
          </div>
        </div>
      </header>

      <main ref={main} tabIndex={-1}>
        {view === 'overview' && (
          <>
            <section className="hero">
              <div className="container">
                <div className="hero-grid">
                  <div className="hero-copy">
                    <a className="hero-release" href="#changelog">
                      <span className="version-dot" aria-hidden="true" />v{VERSION}
                      <span className="hero-release-sep" aria-hidden="true">
                        /
                      </span>
                      {hero.release[lang]}
                      <ArrowRight />
                    </a>
                    <h1>
                      <span>{hero.problem[lang]}</span> <span>{hero.answer[lang]}</span>
                    </h1>
                    <p className="hero-summary">
                      <Rich text={hero.summary[lang]} />
                    </p>
                    <p className="hero-summary">
                      <Rich text={hero.scope[lang]} />
                    </p>
                  </div>
                  <SetupWorkbench lang={lang} />
                </div>

                <dl className="specs">
                  {specs.map(spec => (
                    <div key={spec.term.en}>
                      <dt className="label">{spec.term[lang]}</dt>
                      <dd>
                        <Rich text={spec.value[lang]} />
                        {spec.detail && <small>{spec.detail[lang]}</small>}
                      </dd>
                    </div>
                  ))}
                </dl>
              </div>
            </section>

            <Walkthrough lang={lang} />
            <Requirements lang={lang} />
            <Faq lang={lang} />
          </>
        )}
        {view === 'tools' && <ToolSpec lang={lang} />}
        {/* Keyed by the linked release, so following another release link starts from that one open. */}
        {view === 'changelog' && <Changelog key={release} lang={lang} linked={release} />}
      </main>

      <footer className="footer">
        <div className="container footer-inner">
          <p>{nav.footer[lang]}</p>
          <nav className="footer-links" aria-label={nav.project[lang]}>
            <a href={links.github} target="_blank" rel="noreferrer">
              GitHub
            </a>
            <a href={links.pypi} target="_blank" rel="noreferrer">
              PyPI
            </a>
            <a href={links.guide} target="_blank" rel="noreferrer">
              {nav.guide[lang]}
            </a>
            <a href={links.issues} target="_blank" rel="noreferrer">
              {nav.issues[lang]}
            </a>
          </nav>
        </div>
      </footer>
    </>
  )
}

export default App
